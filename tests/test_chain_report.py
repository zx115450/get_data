"""Diagnostic CLI tests use local, synthetic span records only."""
import json
import sys

import pytest

from agent.chain_report import format_chain, read_chain
from main import main


def span(number, *, trace=1, parent=None, name="cli.gen", start=1, end=1000001, attrs=None):
    return {"trace_id": f"{trace:032x}", "span_id": f"{number:016x}",
            "parent_span_id": None if parent is None else f"{parent:016x}", "name": name,
            "start_time_ns": start, "end_time_ns": end, "status": "OK", "attributes": attrs or {}}


def write_spans(directory, *rows, tail=b""):
    path = directory / "call_chain.jsonl"
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows) + tail)
    return path


def test_end_order_shared_span_ids_and_live_tail(tmp_path, capsys, monkeypatch):
    secret = "private statement, code or tool arguments"
    path = write_spans(
        tmp_path,
        span(2, parent=1, name="agent.tool", start=1001, attrs={"step": 1, "tool": "read_file", "args": secret}),
        span(2, trace=2, parent=1, name="llm.request", start=2000, attrs={"operation": secret, "attempt": 2}),
        span(1, attrs={"prompt": secret}),
        tail=b'{"name":"\xe4',
    )
    monkeypatch.setattr(sys, "argv", ["get-data", "trace-job", str(tmp_path)])
    main()
    text = capsys.readouterr().out
    assert "  cli.gen [OK] 1.000 ms" in text
    assert "    agent.tool [OK] 0.999 ms step=1 tool=read_file" in text
    assert "父记录" in text and "最后一行" in text and secret not in text

    monkeypatch.setattr(sys, "argv", ["get-data", "trace-job", str(path), "--json"])
    main()
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert secret not in raw and report["incomplete_tail"]
    first, second = report["traces"]
    assert first["trace_id"] != second["trace_id"]
    root, child = first["spans"]
    assert root["span_id"] == child["parent_span_id"] and child["depth"] == 1
    assert second["spans"][0]["parent_missing"]
    assert second["spans"][0]["attributes"] == {"operation": "other", "attempt": 2}


def test_show_only_allowed_dimensions(tmp_path):
    path = write_spans(tmp_path,
                       span(1, name="batch.generate", attrs={"count": 30, "ok": 29, "bad": 1, "reused": 0}),
                       span(2, parent=1, name="batch.case", attrs={"index": 5, "input": "secret"}),
                       span(3, parent=2, name="agent.tool", attrs={"tool": "secret", "step": True}),
                       span(4, parent=3, name="secret\nfree text"))
    # A valid final JSON object remains readable without a trailing newline.
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    report = read_chain(path)
    assert not report["incomplete_tail"]
    assert [r["attributes"] for r in report["traces"][0]["spans"]] == [
        {"count": 30, "ok": 29, "bad": 1, "reused": 0}, {"index": 5}, {"tool": "unknown"}, {},
    ]
    assert "secret" not in json.dumps(report)


def test_repair_chain_reports_typed_dimensions(tmp_path):
    expected = [
        ("job.run", None, {"reused_package": False, "special_failed": False}),
        ("job.verify", 1, {"tier": "fast"}),
        ("job.repair", 1, {"attempt": 1, "action": "rewrite"}),
        ("agent.model", 3, {"step": 1, "tool_calls": 0}),
        ("agent.tool", 3, {"step": 2, "tool": "run_self_check", "auto": True}),
        ("job.verify", 1, {"tier": "full"}),
        ("job.batch_repair", 1, {"attempt": 2}),
        ("job.pack", 1, {"artifact": "checker"}),
    ]
    rows = [span(i, name=name, parent=parent, attrs={**attrs, "detail": "private"})
            for i, (name, parent, attrs) in enumerate(expected, 1)]
    rows.extend([
        span(9, parent=1, name="job.repair", attrs={"action": "private", "attempt": True}),
        span(10, parent=1, name="job.run", attrs={"special_failed": 1, "reused_package": "false"}),
        span(11, parent=1, name="agent.model", attrs={"tool_calls": -1}),
    ])
    report = read_chain(write_spans(tmp_path, *reversed(rows)))
    result = report["traces"][0]["spans"]
    assert [row["attributes"] for row in result] == [attrs for _, _, attrs in expected] + [{}, {}, {}]
    text = format_chain(report)
    assert "attempt=1 action=rewrite" in text and "artifact=checker" in text
    assert "private" not in json.dumps(report)


def test_missing_and_invalid_complete_line_fail_quietly(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["get-data", "trace-job", str(tmp_path), "--json"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1 and "call_chain.jsonl" in capsys.readouterr().err
    write_spans(tmp_path, span(1), tail=b'bad sensitive bytes\n')
    with pytest.raises(SystemExit) as exc:
        main()
    captured = capsys.readouterr()
    assert exc.value.code == 1 and not captured.out
    assert "第 2 行" in captured.err and "sensitive" not in captured.err


@pytest.mark.parametrize("records, pattern", [
    ([span(1), span(1)], "重复"),
    ([span(1, parent=2), span(2, parent=1)], "循环"),
    ([span(1, start=10, end=2)], "字段无效"),
])
def test_reject_ambiguous_or_invalid_records(tmp_path, records, pattern):
    with pytest.raises(ValueError, match=pattern):
        read_chain(write_spans(tmp_path, *records))


def test_empty_live_file(tmp_path):
    assert "暂无" in format_chain(read_chain(write_spans(tmp_path)))


def test_errors_only_keeps_visible_ancestors_within_each_trace(tmp_path, monkeypatch, capsys):
    rows = [
        span(1, name="job.run"),
        span(2, parent=1, name="agent.run"),
        {**span(3, parent=2, name="agent.tool"), "status": "ERROR"},
        span(4, parent=2, name="agent.model"),
        span(1, trace=2, name="job.run"),
        span(2, trace=2, parent=1, name="agent.run"),
        {**span(5, trace=2, parent=4, name="agent.tool"), "status": "ERROR"},
        span(1, trace=3, name="job.run"),
    ]
    path = write_spans(tmp_path, *reversed(rows))
    args = ["get-data", "trace-job", str(path), "--errors-only"]
    monkeypatch.setattr(sys, "argv", [*args, "--json"])
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["error_count"] == 2
    assert [[int(s["span_id"], 16) for s in t["spans"]] for t in report["traces"]] == [[1, 2, 3], [5]]
    assert report["traces"][1]["spans"][0]["parent_missing"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    tree = capsys.readouterr().out
    assert "      agent.tool [ERROR]" in tree and "agent.model" not in tree

    write_spans(tmp_path, span(1), tail=b'{"trace')
    main()
    tree = capsys.readouterr().out
    assert "暂无已记录的失败调用" in tree and "最后一行" in tree
    assert read_chain(path, errors_only=True) == {"traces": [], "error_count": 0, "incomplete_tail": True}


def test_gen_trace_dir_wraps_only_the_requested_run(tmp_path, monkeypatch):
    import main as cli
    from agent.call_chain import span as call_span
    from agent.trace import get_trace_path

    bindings = []

    def generate(*args):
        bindings.append(get_trace_path())
        with call_span("batch.generate", count=1):
            pass

    monkeypatch.setattr(cli, "cmd_gen", generate)
    job = tmp_path / "first-run"
    monkeypatch.setattr(sys, "argv", ["get-data", "gen", "--trace-dir", str(job)])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["get-data", "gen"])
    cli.main()
    assert bindings == [job / "agent_trace.jsonl", None]
    traces = read_chain(job)["traces"]
    assert len(traces) == 1
    root, batch = traces[0]["spans"]
    assert (root["name"], batch["name"]) == ("cli.gen", "batch.generate")
    assert root["span_id"] == batch["parent_span_id"]
