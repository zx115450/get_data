"""Use a dedicated Redis for cross-process cache compatibility and PostgreSQL for ownership."""
import json
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import MagicMock, Mock

import pytest

pytest.importorskip("sqlalchemy")
redis = pytest.importorskip("redis")
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event

from server.web import context_cache
from server.web.app import create_app
from server.web.ask_worker import AskWorker
from server.web.config import WebSettings
from server.web.context_cache import PREFIX, ContextCache
from server.web.database import connect
from server.web.models import ModelConfigRevision
from test_web_postgres import ORIGIN, PREFIX as API, _login, _workspace, _write, web_db


def test_redis_settings_are_optional_bounded_and_do_not_echo_credentials():
    opts = {"origin": ORIGIN, "database_url": "postgresql+psycopg://db/test"}
    assert WebSettings(**opts, redis_url="").redis_url is None
    assert "cache-test-secret" not in repr(WebSettings(**opts, redis_url="rediss://app:cache-test-secret@redis/2"))
    with pytest.raises(ValidationError) as error:
        WebSettings(**opts, redis_url="https://app:cache-test-secret@redis/2")
    assert "cache-test-secret" not in str(error.value)
    for ttl in (0, 3601):
        with pytest.raises(ValidationError):
            WebSettings(**opts, redis_ttl_seconds=ttl)


@pytest.fixture
def cached_web(web_db):
    settings, _ = web_db
    url = os.environ.get("GET_DATA_WEB_TEST_REDIS_URL")
    if not url:
        pytest.skip("set GET_DATA_WEB_TEST_REDIS_URL to an isolated Redis database")
    enabled = WebSettings(database_url=settings.database_url, origin=ORIGIN, redis_url=url, redis_ttl_seconds=60)
    app = create_app(enabled)
    worker_engine, worker_sessions = connect(enabled)
    with app.state.sessions() as db:
        cache = db.info["context_cache"]
        engine = db.get_bind()
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            uncached = WebSettings(database_url=settings.database_url, origin=ORIGIN, redis_url=None)
            yield client, worker_sessions, cache, engine, uncached
    finally:
        worker_engine.dispose()


def test_memory_cache_warm_page_edit_forget_isolation_and_corruption(cached_web):
    client, _, cache, engine, _ = cached_web
    actor, _ = _login(client)
    path, csrf = "/me/memories", actor["csrf_token"]
    ident = _write(client, csrf, path, {"category": "preference", "text": "偏好甲"}).json()["id"]
    second = _write(client, csrf, path, {"category": "behavior", "text": "习惯乙"}).json()["id"]
    detail = f"{path}/{ident}"
    k1 = f'{PREFIX}memory:{actor["id"]}:{ident}:1'
    k2 = f'{PREFIX}memory:{actor["id"]}:{ident}:2'
    assert len(client.get(API + path).json()["items"]) == 2
    assert 0 < cache.client.ttl(k1) <= 60
    queries = []
    event.listen(engine, "before_cursor_execute", lambda conn, cur, sql, *args: queries.append(sql))
    assert client.get(API + detail).json()["text"] == "偏好甲"
    assert client.get(API + path, params={"category": "preference"}).json()["items"][0]["id"] == ident
    assert "personal_memories.text" not in " ".join(queries)  # No database text fetched on a hit.
    with TestClient(create_app(client.app.state.settings), base_url=ORIGIN) as admin:
        _login(admin, "admin")
        assert admin.get(API + detail).status_code == 404
    wrong = cache.client.get(f'{PREFIX}memory:{actor["id"]}:{second}:1')
    cache.client.set(k1, wrong, ex=60)
    assert client.get(API + detail).json()["text"] == "偏好甲"
    assert cache.client.get(k1) != wrong
    assert cache.client.pexpire(k1, 0)
    assert client.get(API + detail).json()["text"] == "偏好甲" and cache.client.ttl(k1) > 0
    assert _write(client, csrf, detail, {"expected_version": 1, "category": "knowledge", "text": "更正版"}).is_success
    assert not cache.client.exists(k1)
    assert client.get(API + detail).json()["text"] == "更正版"
    stale = cache.client.get(k2)
    assert _write(client, csrf, detail + "/forget", {"expected_version": 2}, key="forget").is_success
    assert not cache.client.exists(k2)
    cache.client.set(k2, stale, ex=60)  # Simulate an old replica or a missed eviction.
    assert client.get(API + detail).status_code == 404
    assert [r["id"] for r in client.get(API + path).json()["items"]] == [second]
    assert _write(client, csrf, detail + "/forget", {"expected_version": 2}, key="forget").is_success
    assert not cache.client.exists(k2)


def test_cached_history_and_notes_match_preview_submission_and_separate_worker(cached_web):
    client, sessions, cache, engine, uncached = cached_web
    actor, _ = _login(client)
    csrf, owner = actor["csrf_token"], actor["id"]
    _, conv = _workspace(client, actor)
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="redis-fixture", max_calls=1, max_output_tokens=1024))
    config = client.get(API + "/planning-config").json()["id"]
    ask = f"/conversations/{conv}/ask"
    note = f"/conversations/{conv}/revisions/1/context"
    auth = {"acknowledge_external_model": True, "config_revision": config}
    sent = []

    def reply(request):
        sent.append(json.loads(request.user_input))
        yield "这是一条历史回答"

    worker = AskWorker(sessions, reply)
    first = _write(client, csrf, ask, {**auth, "input_revision": 1, "text": "历史问题"})
    assert first.status_code == 201 and worker.tick()
    seq = first.json()["user_seq"]
    assert _write(client, csrf, note, {"expected_version": 0, "text": "固定便笺"}).is_success
    selection = {"input_revision": 1, "text": "下一问", "workspace_context_version": 1}
    preview = ask + "/context-preview"
    cold = _write(client, csrf, preview, selection).json()
    assert cold["history"] == [{"question": "历史问题", "answer": "这是一条历史回答"}]
    for key in (f"history:{owner}:{conv}:1:{seq}", f"note:{owner}:{conv}:1:1"):
        assert 0 < cache.client.ttl(PREFIX + key) <= 60
    queries = []
    event.listen(engine, "before_cursor_execute", lambda conn, cur, sql, *args: queries.append(sql))
    assert _write(client, csrf, preview, selection).json() == cold
    assert not any("messages.blocks" in sql or "workspace_context_revisions.text" in sql for sql in queries)
    with TestClient(create_app(uncached), base_url=ORIGIN) as plain:
        plain.cookies.update(client.cookies)
        assert _write(plain, csrf, preview, selection).json() == cold
    assert _write(client, csrf, ask, {**selection, **auth, "preview_digest": cold["preview_digest"]}).status_code == 201
    assert _write(client, csrf, note, {"expected_version": 1, "text": "当前便笺"}).is_success
    assert _write(client, csrf, preview, selection).status_code == 409
    assert worker.tick() and sent[-1]["workspace_context"] == "固定便笺"
    assert sent[-1]["history"][0]["content"] == "历史问题"
    assert client.get(API + note).json() == {"version": 2, "text": "当前便笺"}
    assert len(_write(client, csrf, preview, {**selection, "workspace_context_version": 2}).json()["history"]) == 2
    omitted = _write(client, csrf, preview, {"input_revision": 1, "text": "独立提问", "include_history": False}).json()
    assert omitted["history"] == [] and omitted["workspace_context"] is None


def test_late_cache_fill_cannot_repopulate_a_forgotten_memory(cached_web, monkeypatch):
    client, _, cache, engine, _ = cached_web
    actor, _ = _login(client)
    csrf = actor["csrf_token"]
    ident = _write(client, csrf, "/me/memories", {"category": "behavior", "text": "临时记录"}).json()["id"]
    path = f"/me/memories/{ident}"
    blocked, release, writer_at_row = Event(), Event(), Event()
    read = cache.client.mget

    def delayed(keys):
        blocked.set()
        assert release.wait(10)
        return read(keys)

    def observe_lock(conn, cursor, sql, *args):
        if "FROM personal_memories" in sql and "FOR UPDATE" in sql:
            writer_at_row.set()

    monkeypatch.setattr(cache.client, "mget", delayed)
    event.listen(engine, "before_cursor_execute", observe_lock)
    with ThreadPoolExecutor(2) as pool:
        get = pool.submit(client.get, API + path)
        assert blocked.wait(10)
        delete = pool.submit(_write, client, csrf, path + "/forget", {"expected_version": 1})
        assert writer_at_row.wait(10) and not delete.done()
        release.set()
        assert get.result().json()["text"] == "临时记录" and delete.result().is_success
    assert not cache.client.exists(f'{PREFIX}memory:{actor["id"]}:{ident}:1')
    assert client.get(API + path).status_code == 404


def test_offline_redis_allows_memory_edit_forget_and_ask_dispatch(web_db):
    settings, _ = web_db
    # A bound, non-listening local port rejects Redis connections without touching an existing service.
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        offline = WebSettings(origin=ORIGIN, database_url=settings.database_url,
                              redis_url=f"redis://127.0.0.1:{port.getsockname()[1]}/0")
        app = create_app(offline)
        with TestClient(app, base_url=ORIGIN) as client:
            actor, _ = _login(client)
            csrf = actor["csrf_token"]
            ident = _write(client, csrf, "/me/memories", {"category": "knowledge", "text": "旧知识"}).json()["id"]
            path = f"/me/memories/{ident}"
            assert client.get(API + path).json()["text"] == "旧知识"
            assert _write(client, csrf, path, {"category": "knowledge", "text": "新知识", "expected_version": 1}).is_success
            assert client.get(API + path).json()["text"] == "新知识"
            assert _write(client, csrf, path + "/forget", {"expected_version": 2}).is_success
            assert client.get(API + path).status_code == 404
            _, conv = _workspace(client, actor)
            with app.state.sessions.begin() as db:
                db.add(ModelConfigRevision(provider="openai", model="local", max_calls=1, max_output_tokens=1024))
            config = client.get(API + "/planning-config").json()["id"]
            ask = f"/conversations/{conv}/ask"
            worker = AskWorker(app.state.sessions, lambda _: iter(["正常回答"]))
            for question in ("第一问", "第二问"):
                body = {"text": question, "input_revision": 1}
                preview = _write(client, csrf, ask + "/context-preview", body).json()
                assert _write(client, csrf, ask, {**body, "config_revision": config, "acknowledge_external_model": True,
                              "preview_digest": preview["preview_digest"]}).status_code == 201
                assert worker.tick()
            assert preview["history"] == [{"question": "第一问", "answer": "正常回答"}]


def test_unavailable_cache_uses_database_loader_and_limits_repeat_attempts(monkeypatch):
    connection = MagicMock()
    connection.mget.side_effect = redis.ConnectionError("offline")
    cache = ContextCache(connection, 60)
    load = Mock(return_value={1: "数据库原文"})
    for _ in range(2):
        assert cache.read_texts({1: "memory:fixture"}, load) == {1: "数据库原文"}
    assert load.call_count == 2 and connection.mget.call_count == 1
    connection.delete.side_effect = redis.TimeoutError()
    cache.discard("memory:fixture")
    now = context_cache.monotonic() + 6
    monkeypatch.setattr(context_cache, "monotonic", lambda: now)
    connection.mget.side_effect = None
    connection.mget.return_value = [None]
    assert cache.read_texts({1: "memory:fixture"}, load) == {1: "数据库原文"}
    assert connection.mget.call_count == 2
