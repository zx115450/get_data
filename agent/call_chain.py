"""OpenTelemetry spans for local jobs, exported as they finish."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from functools import lru_cache, partial
from pathlib import Path

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .trace import append_jsonl, get_trace_path


# SimpleSpanProcessor calls the exporter synchronously in the context ending the span.
_active_sink: ContextVar[Path | None] = ContextVar("call_chain_sink", default=None)


class _JobExporter(SpanExporter):
    def export(self, spans):
        sink = _active_sink.get()
        if sink is None:
            return SpanExportResult.FAILURE
        for item in spans:
            ctx = item.get_span_context()
            row = {
                "trace_id": trace.format_trace_id(ctx.trace_id),
                "span_id": trace.format_span_id(ctx.span_id),
                "parent_span_id": trace.format_span_id(item.parent.span_id) if item.parent else None,
                "name": item.name,
                "start_time_ns": item.start_time,
                "end_time_ns": item.end_time,
                "status": item.status.status_code.name,
                "attributes": dict(item.attributes or {}),
            }
            if not append_jsonl(sink.with_name("call_chain.jsonl"), row):
                return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS


@lru_cache(maxsize=1)
def _tracer():
    # Use a private provider so an embedding application keeps its own SDK configuration.
    provider = TracerProvider(resource=Resource({"service.name": "get-data"}), shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(_JobExporter()))
    return provider.get_tracer("get_data.agent")


class CallSpan:
    def __init__(self, sdk_span: trace.Span):
        self._span = sdk_span
        self.failed = False

    def set_attribute(self, key, value):
        self._span.set_attribute(key, value)

    def set_status_error(self):
        self.failed = True
        self._span.set_status(trace.StatusCode.ERROR)


@contextmanager
def span(name: str, *, parent_traceparent: str | None = None, start_time_ns: int | None = None, **attributes):
    sink = get_trace_path()
    if sink is None:
        yield CallSpan(trace.INVALID_SPAN)
        return
    # A job or CLI invocation nested under another sink must start its own trace.
    parent = None if _active_sink.get() == sink else Context()
    if parent_traceparent is not None:
        parent = TraceContextTextMapPropagator().extract({"traceparent": parent_traceparent}, context=Context())
    token = _active_sink.set(sink)
    try:
        with _tracer().start_as_current_span(
            name, context=parent, attributes=attributes, start_time=start_time_ns,
            record_exception=False, set_status_on_exception=False,
        ) as sdk_span:
            call = CallSpan(sdk_span)
            try:
                yield call
            except BaseException:
                call.set_status_error()
                raise
            else:
                if not call.failed:
                    sdk_span.set_status(trace.StatusCode.OK)
    finally:
        _active_sink.reset(token)


def current_ids() -> dict[str, str]:
    sink = _active_sink.get()
    if sink is None or sink != get_trace_path():
        return {}
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid or not ctx.trace_flags.sampled:
        return {}
    return {"trace_id": trace.format_trace_id(ctx.trace_id), "span_id": trace.format_span_id(ctx.span_id)}


def capture(fn):
    """Capture a fresh context per queued task, including the job sink and parent span."""
    return partial(copy_context().run, fn)
