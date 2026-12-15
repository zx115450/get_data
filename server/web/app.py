"""ASGI factory: uvicorn server.web.app:create_app --factory (never server.app)."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from . import (
    accounts, ask, auth, context_preview, events, knowledge_lookup, memory, provider_settings, runs,
    tool_confirm, usage, workspace, workspace_context,
)
from .config import WebSettings
from . import artifacts, execution_trace, generation, provenance, service_accounts
from .database import connect
from .http import RequestBoundary, WebError, error_response
from .security import new_token


def create_app(settings: WebSettings | None = None) -> FastAPI:
    settings = settings or WebSettings()
    engine, sessions = connect(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.dummy_password_hash = auth.PASSWORDS.hash(new_token())
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="对话式造数据平台", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.sessions = sessions
    app.add_middleware(RequestBoundary)
    # EventSource connects to :8001 directly so Vite cannot buffer SSE frames.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.exception_handler(WebError)
    async def business_error(request: Request, error: WebError):
        return error_response(request.state.request_id, error)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError):
        # Do not echo input values, which might contain passwords, private code, or large texts.
        invalid = WebError(422, "INVALID_INPUT", "请求字段不符合接口要求。")
        return error_response(request.state.request_id, invalid)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        return error_response(request.state.request_id, WebError(
            error.status_code, "HTTP_ERROR", "无法处理该请求。", headers=error.headers,
        ))

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, error: SQLAlchemyError):
        logging.getLogger(__name__).error("database failure request_id=%s type=%s",
                                          request.state.request_id, type(error).__name__)
        return error_response(request.state.request_id, WebError(
            503, "DATABASE_UNAVAILABLE", "暂时无法保存或读取数据，请稍后重试。", retryable=True,
        ))

    for router in (auth.router, workspace.router, workspace_context.router, context_preview.router, runs.router,
                   events.router, ask.router, knowledge_lookup.router, memory.router,
                   provider_settings.router, usage.router, accounts.router, provenance.router, service_accounts.router,
                   artifacts.router, generation.router, execution_trace.router, tool_confirm.router):
        app.include_router(router, prefix="/api/v1")
    return app
