"""PostgreSQL integration tests with a stub model and trusted local fixture programs."""
from __future__ import annotations

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import pytest

pytest.importorskip("sqlalchemy", reason="install the web extra to test the Web API")
pytest.importorskip("alembic.command")
pytest.importorskip("argon2")
pytest.importorskip("psycopg")

from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from pipeline.generation_kit import run_generation_kit
from server.web import auth as web_auth
from server.web import provider_client
from server.web.app import create_app
from server.web.ask_choices import CHOICES_MARKER
from server.web.ask_worker import AskWorker
from server.web.auth import PASSWORDS
from server.web.config import DatabaseSettings, WebSettings
from server.web.database import connect
from server.web.models import AskTurn, AuditLog, Conversation, ModelConfigRevision, Run, SessionRecord, StageAttempt, User
from server.web.security import SESSION_COOKIE, token_digest
from server.web.workflow.planning import ModelReply
from server.web.workflow.preview import execute_preview
from server.web.workflow.scheduler import PlanningScheduler, PreviewScheduler

PREFIX = "/api/v1"
ORIGIN = "https://testserver"
PASSWORD = "synthetic password for tests"
MATERIALS = {"statement": "输出整数 42。", "standard_source": "print(42)\n", "language": "python"}


@pytest.fixture
def web_db(monkeypatch):
    url = os.environ.get("GET_DATA_WEB_TEST_DATABASE_URL")
    if not url:
        pytest.skip("set GET_DATA_WEB_TEST_DATABASE_URL to a dedicated PostgreSQL test database")
    # A deployed private bucket must never receive objects from the normal regression suite.
    for field in ("ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY", "SECURE"):
        monkeypatch.delenv("GET_DATA_WEB_MINIO_" + field, raising=False)
    monkeypatch.delenv("GET_DATA_WEB_REDIS_URL", raising=False)
    if test_cache := os.environ.get("GET_DATA_WEB_TEST_REDIS_URL"):
        monkeypatch.setenv("GET_DATA_WEB_REDIS_URL", test_cache)
    schema = "web_test_" + uuid4().hex
    url = make_url(url)
    query = dict(url.query)
    query["options"] = f"-c search_path={schema}"
    scoped_url = url.set(query=query).render_as_string(hide_password=False)
    root, _ = connect(DatabaseSettings(database_url=url.render_as_string(hide_password=False)))
    with root.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        monkeypatch.setenv("GET_DATA_WEB_DATABASE_URL", scoped_url)
        migration = Path(__file__).resolve().parents[1] / "alembic-web.ini"
        command.upgrade(Config(str(migration)), "head")
        settings = WebSettings(database_url=scoped_url, origin=ORIGIN)
        engine, sessions = connect(settings)
        try:
            pw = PASSWORDS.hash(PASSWORD)
            with sessions.begin() as db:
                db.add_all([User(username="alice", role="user", password_hash=pw),
                            User(username="admin", role="admin", password_hash=pw),
                            ModelConfigRevision(provider="fixture", model="no-model", max_calls=1,
                                                max_output_tokens=100)])
            yield settings, sessions
        finally:
            engine.dispose()
    finally:
        with root.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


def _login(client, username="alice"):
    response = client.post(f"{PREFIX}/auth/login", headers={"Origin": ORIGIN},
                           json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json(), response


def _write(client, csrf, path, body, *, key=None, origin=ORIGIN):
    return client.post(PREFIX + path, headers={"Origin": origin, "X-CSRF-Token": csrf,
                                             "Idempotency-Key": key or uuid4().hex}, json=body)


def _workspace(client, actor, materials=MATERIALS):
    csrf = actor["csrf_token"]
    problem = _write(client, csrf, "/problems", {"title": "测试题", "materials": materials})
    assert problem.status_code == 201, problem.text
    problem_id = problem.json()["id"]
    conversation = _write(client, csrf, "/conversations", {"title": "造数", "problem_id": problem_id})
    assert conversation.status_code == 201, conversation.text
    return problem_id, conversation.json()["id"]


def _ask_events(stream):
    events = []
    for frame in stream.split("\n\n"):
        if frame.startswith("event: "):
            event, data = frame.split("\n", 1)
            events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def test_ask_stream_delivers_live_delta_then_replays_approved_history(web_db):
    settings, sessions = web_db
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="fixture-ask", max_calls=1, max_output_tokens=500))
    calls = []
    release = Event()
    choice = {"type": "choices", "purpose": "clarify", "options": [
        {"label": "最小值", "value": "使用最小合法输入"},
        {"label": "最大值", "value": "使用最大合法输入"}]}

    def transport(request):
        calls.append(json.loads(request.user_input))
        if len(calls) == 1:
            yield "先确认"
            assert release.wait(10)
            yield "边界。" + CHOICES_MARKER[:4]
            yield CHOICES_MARKER[4:] + json.dumps(choice, ensure_ascii=False)
        else:
            yield "已按选择调整草案。"

    worker = AskWorker(sessions, transport)
    app = create_app(settings)
    with (TestClient(app, base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(client)
        _login(other, "admin")
        csrf = actor["csrf_token"]
        problem_id, conversation_id = _workspace(client, actor)
        path = f"/conversations/{conversation_id}"
        config = client.get(PREFIX + "/planning-config").json()
        body = {"text": "如何覆盖边界？", "input_revision": 1, "config_revision": config["id"],
                "acknowledge_external_model": True}
        assert client.get(PREFIX + path + "/ask/latest").json() is None
        assert _write(client, csrf, path + "/messages", {"text": "PRIVATE-UNSENT-NOTE"}).status_code == 201
        assert _write(client, csrf, path + "/ask", {**body, "acknowledge_external_model": False}).status_code == 422
        first = _write(client, csrf, path + "/ask", body, key="ask-once")
        assert first.status_code == 201 and first.json()["status"] == "queued"
        assert _write(client, csrf, path + "/ask", body, key="ask-once").json() == first.json()
        assert _write(client, csrf, path + "/ask", body).status_code == 409
        ask_url = PREFIX + path + "/ask/" + first.json()["id"] + "/stream"
        assert other.get(ask_url).status_code == other.get(PREFIX + path + "/ask/latest").status_code == 404

        async def read_live():
            # Feed the real ASGI application directly to inspect chunks as they are sent.
            # TestClient normally buffers a streaming response until its producer exits.
            frames = []
            scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                     "http_version": "1.1", "method": "GET", "scheme": "https", "path": ask_url,
                     "query_string": b"", "headers": [(b"cookie", (SESSION_COOKIE + "=" + client.cookies.get(SESSION_COOKIE)).encode())]}

            async def receive():
                await asyncio.Event().wait()

            async def send(message):
                if message["type"] == "http.response.start":
                    assert message["status"] == 200
                    return
                frame = message.get("body", b"").decode()
                frames.append(frame)
                if "event: delta" in frame and not release.is_set():
                    assert "先确认" in frame and "边界。" not in frame
                    release.set()

            await asyncio.wait_for(app(scope, receive, send), timeout=10)
            return "".join(frames)

        with ThreadPoolExecutor(max_workers=1) as executor:
            task = executor.submit(worker.tick)
            try:
                frames = asyncio.run(read_live())
            finally:
                release.set()
            assert task.result()
        live = _ask_events(frames)
        replay = client.get(ask_url, headers={"Last-Event-ID": "ignored"})
        latest = client.get(PREFIX + path + "/ask/latest").json()
        assert latest["status"] == "completed" and latest["input_revision"] == 1
        assert latest["assistant_seq"] == latest["user_seq"] + 1
        messages = client.get(PREFIX + path + "/messages").json()
        assert [m["role"] for m in messages] == ["user", "user", "assistant"]
        answer = messages[-1]
        text = "先确认边界。"
        assert answer["blocks"] == [{"type": "text", "markdown": text}, choice]
        assert live == [("delta", {"text": "先确认"}), ("delta", {"text": "边界。"}), ("done", {"message": answer})]
        assert _ask_events(replay.text) == [("delta", {"text": text}), ("done", {"message": answer})]
        with sessions() as db:
            assert db.get(AskTurn, UUID(first.json()["id"])).draft_text == text
        assert calls[0]["history"] == []
        assert "PRIVATE-UNSENT-NOTE" not in str(calls) and "print(42)" not in str(calls)

        selected = choice["options"][0]["value"]
        second = _write(client, csrf, path + "/ask", {**body, "text": selected})
        assert second.status_code == 201
        assert worker.tick()
        assert calls[1]["question"] == selected
        assert calls[1]["history"] == [{"role": "user", "content": body["text"]}, {"role": "assistant", "content": text}]
        second_replay = client.get(PREFIX + path + "/ask/" + second.json()["id"] + "/stream")
        plain = client.get(PREFIX + path + "/messages").json()[-1]
        assert plain["blocks"] == [{"type": "text", "markdown": "已按选择调整草案。"}]
        assert _ask_events(second_replay.text)[-1] == ("done", {"message": plain})
        assert _write(client, csrf, f"/problems/{problem_id}/revisions",
                      {"expected_version": 1, "materials": {**MATERIALS, "statement": "新版题面"}}).status_code == 201
        assert _write(client, csrf, path + "/ask", body).status_code == 409
        third = _write(client, csrf, path + "/ask", {**body, "input_revision": 2}).json()

        def broken(request):
            assert json.loads(request.user_input)["history"] == []
            yield "未完成" + CHOICES_MARKER + json.dumps(choice, ensure_ascii=False)
            raise RuntimeError("PRIVATE-TRANSPORT-ERROR")

        failing = AskWorker(sessions, broken)
        assert failing.tick() and not failing.tick()
        failed_stream = client.get(PREFIX + path + "/ask/" + third["id"] + "/stream").text
        assert "event: failed" in failed_stream and "event: done" not in failed_stream
        assert all(fragment not in failed_stream for fragment in ("PRIVATE-TRANSPORT-ERROR", CHOICES_MARKER, selected))
        assert client.get(PREFIX + path + "/ask/latest").json()["assistant_seq"] is None
        # A worker crash after the durable claim cannot repeat a possibly billed request.
        fourth = _write(client, csrf, path + "/ask", {**body, "input_revision": 2}).json()
        claim = worker._claim()
        assert str(claim) == fourth["id"]
        with sessions.begin() as db:
            db.get(AskTurn, claim).deadline = db.scalar(select(func.now()))
        assert not worker.tick() and len(calls) == 2
        assert client.get(PREFIX + path + "/ask/latest").json()["status"] == "failed"


def test_web_factory_does_not_expose_legacy_routes():
    # Engine construction/OpenAPI inspection does not connect to the database.
    app = create_app(WebSettings(database_url="postgresql+psycopg://dev:dev@localhost/dev", origin=ORIGIN))
    paths = app.openapi()["paths"]
    assert paths and all(path.startswith("/api/v1/") for path in paths)
    assert f"{PREFIX}/auth/login" in paths
    assert f"{PREFIX}/runs/{{run_id}}/cancel" in paths
    assert "application/zip" in paths[f"{PREFIX}/runs/{{run_id}}/generation-kit.zip"]["get"]["responses"]["200"]["content"]


def test_personal_workers_pin_original_owner_and_model_and_meter_failed_stream(web_db, monkeypatch):
    settings, sessions = web_db
    settings = settings.model_copy(update={"credential_key": SecretStr(Fernet.generate_key().decode())})
    ask = AskWorker(sessions, settings=settings)
    plan = PlanningScheduler(sessions, settings=settings)
    requests = []

    def endpoint(request):
        body = json.loads(request.content)
        hostname = request.headers["host"]
        requests.append((hostname, request.url.path, request.headers["authorization"], body["model"]))
        model = body["model"]
        assert body["stream_options"] == {"include_usage": True} and body["stream"] is True
        assert body["max_tokens"] == 550 and "standard_source" not in body["messages"][1]["content"]
        reason = "length" if model == "vendor/new" else "stop"
        if "approved_requirements" in body["messages"][1]["content"]:
            text = json.dumps({
                "kind": "plan", "allocation": {"total_files": 15, "allocations": [{"category": "small", "count": 15}]},
                "constraints": {"n": {"type": "int", "min": 1, "max": 100}}, "edge_cases": [],
                "special_constraints": [], "evidence": {"n": {"field": "note", "quote": "1 <= n <= 100"}}, "remarks": [],
            })
            usage = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
        else:
            text = "答复"
            usage = {"total_tokens": 11} if model == "vendor/old" else {"prompt_tokens": 10, "completion_tokens": 2}
        chunks = [
            {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
            {"choices": [], "usage": usage},
        ]
        frames = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames.encode())

    http = httpx.MockTransport(endpoint)
    monkeypatch.setattr(provider_client, "public_address", lambda *_: "93.184.216.34")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, request: http.handle_request(request))

    def save(owner, name):
        url = f"https://{name}.example/v1"
        owner_id = UUID(owner["id"])
        with sessions.begin() as db:
            row = ModelConfigRevision(provider="openai-compatible", model=f"vendor/{name}", owner_id=owner_id,
                                      base_url=url, encrypted_api_key=provider_client.seal_key(settings, owner_id, url, name),
                                      max_calls=1, max_output_tokens=550)
            db.add(row)
            db.flush()
            return row.id

    with (TestClient(create_app(settings), base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(client)
        admin, _ = _login(other, "admin")
        old = save(actor, "old")
        alien = save(admin, "other")
        _, conversation = _workspace(client, actor)
        path = f"/conversations/{conversation}"
        config = client.get(PREFIX + "/planning-config").json()
        assert config["id"] == old
        consent = {"config_revision": old, "input_revision": 1, "acknowledge_external_model": True}
        question = {**consent, "text": "请给建议。"}
        assert _write(client, actor["csrf_token"], path + "/ask", {**question, "config_revision": alien}).status_code == 409
        assert _write(client, actor["csrf_token"], path + "/ask", question).status_code == 201
        created = _write(client, actor["csrf_token"], path + "/planning-runs", {
            **consent, "scope_version": config["scope_version"], "goal": "规划 15 组测试"})
        assert created.status_code == 201
        run_id = UUID(created.json()["id"])
        new = save(actor, "new")
        assert client.get(PREFIX + "/planning-config").json()["id"] == new
        assert client.get(PREFIX + "/me/usage").json()["totals"]["calls"] == 0
        assert ask.tick() and not ask.tick()
        assert client.get(PREFIX + path + "/ask/latest").json()["status"] == "completed"

        assert plan.tick()
        waiting = _snapshot(client, run_id)
        assert _decide(client, actor, run_id, waiting, _gate(waiting), {"action": "answer", "answers": {
            "total_files": 15, "coverage": ["small"], "comparison": "tokens", "note": "1 <= n <= 100", "judge": "standard",
        }}).status_code == 200
        assert plan.tick()
        summary = _snapshot(client, run_id)
        assert "https://old.example/v1" in _gate(summary)["card"]["next_action"]
        assert _decide(client, actor, run_id, summary, _gate(summary), {"action": "approve"}).status_code == 200
        assert plan.tick() and not plan.tick()
        review = _snapshot(client, run_id)
        assert review["plans"][-1]["plan"]["total_files"] == 15
        assert _decide(client, actor, run_id, review, _gate(review), {"action": "approve"}).json()["run"]["status"] == "PLAN_READY"

        assert _write(client, actor["csrf_token"], path + "/ask", {**question, "config_revision": new}).status_code == 201
        assert ask.tick() and not ask.tick()
        assert client.get(PREFIX + path + "/ask/latest").json()["status"] == "failed"
        assert client.get(PREFIX + "/me/usage").json()["totals"] == {
            "calls": 3, "input_tokens": 22, "output_tokens": 5, "total_tokens": 38, "unknown_calls": 1,
        }
        assert other.get(PREFIX + "/me/usage").json()["totals"]["calls"] == 0
        assert requests == [("old.example", "/v1/chat/completions", "Bearer old", "vendor/old")] * 2 + [
            ("new.example", "/v1/chat/completions", "Bearer new", "vendor/new")]


def test_ask_worker_enforces_separate_body_and_choices_budgets(web_db):
    settings, sessions = web_db
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="fixture-ask", max_calls=1, max_output_tokens=500))
    body_limit = "界" * 21845 + "!"
    assert len(body_limit.encode()) == 64 * 1024
    choices = {"type": "choices", "purpose": "plan", "options": [
        {"label": "均衡", "value": "覆盖所有规模"}, {"label": "边界优先", "value": "增加边界组数"}]}
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation_id = _workspace(client, actor)
        path = f"/conversations/{conversation_id}"
        config = client.get(PREFIX + "/planning-config").json()
        request = {"input_revision": 1, "config_revision": config["id"], "acknowledge_external_model": True}

        def run(question, chunks):
            response = _write(client, actor["csrf_token"], path + "/ask", {**request, "text": question})
            assert response.status_code == 201, response.text
            assert AskWorker(sessions, lambda _: iter(chunks)).tick()
            return _ask_events(client.get(PREFIX + path + "/ask/" + response.json()["id"] + "/stream").text)

        valid = run("给出两种计划", [body_limit, CHOICES_MARKER, json.dumps(choices, ensure_ascii=False)])
        assert valid[-1][0] == "done"
        assert valid[-1][1]["message"]["blocks"] == [{"type": "text", "markdown": body_limit}, choices]
        oversized = run("调整计划", ["可编辑的正文。", CHOICES_MARKER, "界" * 5500])
        assert oversized[-1][0] == "done"
        assert oversized[-1][1]["message"]["blocks"] == [{"type": "text", "markdown": "可编辑的正文。"}]
        failed = run("继续调整", [body_limit, "!"])
        assert failed[-1][0] == "failed" and failed[-1][1]["code"] == "ASK_OUTPUT_LIMIT"


def test_cookie_csrf_rate_limit_and_revocation(web_db, monkeypatch):
    monkeypatch.setattr(web_auth, "time", SimpleNamespace(time=lambda: 3600))
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        assert client.get(f"{PREFIX}/auth/me").status_code == 401
        assert client.post(f"{PREFIX}/auth/login", json={"username": "alice", "password": PASSWORD}).status_code == 403
        actor, response = _login(client)
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
        raw = client.cookies.get(SESSION_COOKIE)
        with sessions() as db:
            assert db.get(SessionRecord, raw) is None
            assert db.get(SessionRecord, token_digest(raw)) is not None
        assert _write(client, actor["csrf_token"], "/problems", {}, origin="https://elsewhere.test").status_code == 403
        assert _write(client, "bad", "/problems", {}).status_code == 403
        assert _write(client, actor["csrf_token"], "/auth/logout", None).status_code == 204
        client.cookies.set(SESSION_COOKIE, raw, path="/api/v1")
        assert client.get(f"{PREFIX}/auth/me").status_code == 401

        for expected in [401] * 5 + [429]:
            failed = client.post(f"{PREFIX}/auth/login", headers={"Origin": ORIGIN},
                                 json={"username": "wrong-user", "password": "not the password"})
            assert failed.status_code == expected, failed.text
            assert "not the password" not in failed.text
        with sessions() as db:
            assert db.scalar(select(func.count()).select_from(AuditLog)
                             .where(AuditLog.result == "rate_limited")) == 1


def test_owner_isolation_includes_admin_and_foreign_references(web_db):
    settings, sessions = web_db
    with (TestClient(create_app(settings), base_url=ORIGIN) as alice,
          TestClient(create_app(settings), base_url=ORIGIN) as admin):
        actor, _ = _login(alice)
        admin_actor, _ = _login(admin, "admin")
        problem_id, conversation_id = _workspace(alice, actor)
        analysis = alice.get(f"{PREFIX}/analysis-config").json()
        run = _write(alice, actor["csrf_token"], f"/conversations/{conversation_id}/runs", {
            "input_revision": 1, "config_revision": analysis["id"], "goal": "测试", "acknowledge_analysis": True,
        })
        assert run.status_code == 201, run.text
        run_id = run.json()["id"]
        for path in (f"/problems/{problem_id}", f"/problems/{problem_id}/revisions/1",
                     f"/conversations/{conversation_id}/messages", f"/conversations/{conversation_id}/runs",
                     f"/runs/{run_id}", f"/runs/{run_id}/events", f"/runs/{run_id}/analysis-config"):
            assert admin.get(PREFIX + path).status_code == 404
        assert admin.get(f"{PREFIX}/conversations").json() == []
        assert _write(admin, admin_actor["csrf_token"], "/conversations",
                      {"title": "无授权引用", "problem_id": problem_id}).status_code == 404
        assert _write(admin, admin_actor["csrf_token"], f"/runs/{run_id}/cancel",
                      {"expected_version": 1}).status_code == 404
        with pytest.raises(IntegrityError), sessions.begin() as db:
            db.add(Conversation(owner_id=UUID(admin_actor["id"]), problem_id=UUID(problem_id),
                                title="invalid foreign reference"))


def test_snapshots_events_and_replays_survive_new_app_instances(web_db):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        csrf = actor["csrf_token"]
        cookie = client.cookies.get(SESSION_COOKIE)
        problem_id, conversation_id = _workspace(client, actor)
        messages = f"/conversations/{conversation_id}/messages"
        message = _write(client, csrf, messages, {"text": "多行\n```python\nprint(42)\n```"}, key="message-1")
        assert message.status_code == 201
        assert _write(client, csrf, messages, {"text": "不同内容"}, key="message-1").status_code == 409
        runs = f"/conversations/{conversation_id}/runs"
        config = client.get(f"{PREFIX}/analysis-config").json()
        body = {"input_revision": 1, "config_revision": config["id"], "goal": "覆盖边界", "acknowledge_analysis": True}
        assert _write(client, csrf, runs, {**body, "acknowledge_analysis": False}).status_code == 422
        started = _write(client, csrf, runs, body, key="run-1")
        assert started.status_code == 201, started.text
        assert _write(client, csrf, runs, body).json()["error"]["code"] == "ACTIVE_RUN_EXISTS"
        revision = _write(client, csrf, f"/problems/{problem_id}/revisions", {
            "expected_version": 1, "materials": {**MATERIALS, "statement": "新题面"},
        })
        assert revision.status_code == 201, revision.text

    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="fixture", model="new-revision", max_calls=2, max_output_tokens=200))

    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        client.cookies.set(SESSION_COOKIE, cookie, path="/api/v1")
        assert client.get(f"{PREFIX}/auth/me").json() == actor
        run = started.json()
        path = f"/runs/{run['id']}"
        assert client.get(PREFIX + path).json() == run
        assert client.get(f"{PREFIX}{path}/analysis-config").json() == config
        assert client.get(PREFIX + messages).json() == [message.json()]
        assert _write(client, csrf, runs, body, key="run-1").json() == run
        assert client.get(f"{PREFIX}/problems/{problem_id}/revisions/1").json()["materials"]["statement"] == MATERIALS["statement"]
        stop = _write(client, csrf, f"{path}/cancel", {"expected_version": run["version"]}, key="stop")
        assert stop.status_code == 202 and stop.json()["status"] == "CANCELLED"
        assert _write(client, csrf, f"{path}/cancel", {"expected_version": 1}, key="stop").json() == stop.json()
        assert _write(client, csrf, runs, body).json()["error"]["code"] == "VERSION_CONFLICT"
        events = client.get(f"{PREFIX}{path}/events").json()
        assert [event["seq"] for event in events] == [1, 2]
        assert [event["run_version"] for event in events] == [1, 2]
        assert client.get(f"{PREFIX}{path}/events?after=1").json() == events[1:]
        assert client.get(PREFIX + path).json()["last_event_seq"] == events[-1]["seq"]


def test_concurrent_run_submissions_are_idempotent_and_unique(web_db):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation_id = _workspace(client, actor)
        config = client.get(f"{PREFIX}/analysis-config").json()
        body = {"input_revision": 1, "config_revision": config["id"], "goal": "并发测试", "acknowledge_analysis": True}
        barrier = Barrier(3, timeout=10)

        def submit(key):
            barrier.wait()
            return _write(client, actor["csrf_token"], f"/conversations/{conversation_id}/runs", body, key=key)

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(submit, ["same", "same", "other"]))
        # Either key can win, but there is only one new run and replays agree.
        assert results[0].status_code == results[1].status_code
        assert any(result.status_code == 201 for result in results)
        assert {result.status_code for result in results} == {201, 409}
        ids = {result.json()["id"] for result in results if result.status_code == 201}
        assert len(ids) == 1
        with sessions() as db:
            assert db.scalar(select(func.count()).select_from(Run)) == 1


PREVIEW_ANSWERS = {"total_files": 6, "coverage": ["small", "boundary"], "comparison": "tokens", "note": "无"}


def _preview(client, actor):
    _, conversation_id = _workspace(client, actor)
    response = _write(client, actor["csrf_token"], f"/conversations/{conversation_id}/preview-runs", {
        "input_revision": 1, "goal": "演练边界数据分配", "acknowledge_preview": True,
    })
    assert response.status_code == 201, response.text
    return UUID(response.json()["id"])


def _snapshot(client, run_id):
    response = client.get(f"{PREFIX}/runs/{run_id}/workflow")
    assert response.status_code == 200, response.text
    return response.json()


def _gate(snapshot):
    return next(item for item in snapshot["decisions"] if item["status"] == "PENDING")


def _decide(client, actor, run_id, snapshot, card, action, *, key=None):
    return _write(client, actor["csrf_token"], f"/runs/{run_id}/decisions/{card['id']}", {
        "expected_version": snapshot["run"]["version"], "fingerprint": card["fingerprint"], **action,
    }, key=key)


def test_preview_waits_across_restart_edits_plan_and_requires_each_gate(web_db):
    settings, sessions = web_db
    scheduler = PreviewScheduler(sessions)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        run_id = _preview(client, actor)
        assert scheduler.tick()
        before = _snapshot(client, run_id)
        assert before["run"]["status"] == "WAITING_USER"
        assert not scheduler.tick()
        cookie = client.cookies.get(SESSION_COOKIE)

    scheduler = PreviewScheduler(sessions)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        client.cookies.set(SESSION_COOKIE, cookie, path="/api/v1")
        assert _snapshot(client, run_id) == before
        card = _gate(before)
        response = _decide(client, actor, run_id, before, card, {
            "action": "answer", "answers": {**PREVIEW_ANSWERS, "total_files": 1},
        })
        assert response.status_code == 422 and not scheduler.tick()
        submitted = {"action": "answer", "answers": PREVIEW_ANSWERS}
        for _ in range(2):
            response = _decide(client, actor, run_id, before, card, submitted, key="same-answer")
            assert response.status_code == 200, response.text
        assert scheduler.tick() and not scheduler.tick()
        s1 = _snapshot(client, run_id)
        assert s1["run"]["stage"] == "S1" and _gate(s1)["card"]["next_stage"] == "S2"
        approve = {"action": "approve"}
        barrier = Barrier(2, timeout=10)

        def approve_s1(_):
            barrier.wait()
            return _decide(client, actor, run_id, s1, _gate(s1), approve).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(approve_s1, range(2))) == [200, 409]
        assert scheduler.tick() and not scheduler.tick()
        s2 = _snapshot(client, run_id)
        old = _gate(s2)
        assert s2["steps"][2]["status"] == "WAITING_USER"
        revision = _decide(client, actor, run_id, s2, old, {
            "action": "revise_plan", "reason": "增加边界覆盖", "allocation": {
                "total_files": 6, "allocations": [{"category": "small", "count": 2}, {"category": "boundary", "count": 4}],
            },
        })
        assert revision.status_code == 200, revision.text
        assert not scheduler.tick()
        revised = _snapshot(client, run_id)
        assert [plan["number"] for plan in revised["plans"]] == [1, 2]
        stale = _decide(client, actor, run_id, revised, old, approve)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "DECISION_STALE"
        assert _decide(client, actor, run_id, revised, _gate(revised), approve).status_code == 200
        for stage, next_stage in (("S4", "S5"), ("S5", "S6")):
            assert scheduler.tick() and not scheduler.tick()
            snapshot = _snapshot(client, run_id)
            assert snapshot["run"]["stage"] == stage
            assert _gate(snapshot)["card"]["next_stage"] == next_stage
            assert _decide(client, actor, run_id, snapshot, _gate(snapshot), approve).status_code == 200
        assert scheduler.tick() and not scheduler.tick()
        done = _snapshot(client, run_id)
        assert done["run"]["status"] == "PREVIEW_DONE"
        assert client.get(f"{PREFIX}/runs/{run_id}/generation-kit.zip").status_code == 404
        assert [attempt["stage"] for attempt in done["attempts"]] == ["S1", "S1", "S2", "S4", "S5", "S6"]
        assert "不属于造数成功" in done["steps"][-1]["output"]["details"][0]
        assert client.get(f"{PREFIX}/runs/{run_id}/events/stream", headers={"Last-Event-ID": f"{uuid4()}:1"}).status_code == 400


def test_preview_recovers_expired_lease_and_cannot_publish_after_cancel(web_db):
    settings, sessions = web_db
    scheduler = PreviewScheduler(sessions)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        csrf = actor["csrf_token"]
        run_id = _preview(client, actor)
        first = scheduler.claim()
        assert first is not None and first.run_id == run_id and scheduler.claim() is None
        with sessions.begin() as db:
            attempt = db.get(StageAttempt, (run_id, first.number))
            attempt.expires_at = db.scalar(select(func.clock_timestamp()))
        assert scheduler.recover_expired() == 1
        interrupted = _snapshot(client, run_id)
        assert interrupted["run"]["status"] == "INTERRUPTED"
        assert not scheduler.finish(first, execute_preview(first.work))
        response = _write(client, csrf, f"/runs/{run_id}/resume", {"expected_version": interrupted["run"]["version"]})
        assert response.status_code == 202 and response.json()["status"] == "QUEUED"
        second = scheduler.claim()
        assert second is not None and second.run_id == run_id and second.number > first.number
        assert not scheduler.finish(first, execute_preview(first.work))
        running = _snapshot(client, run_id)
        response = _write(client, csrf, f"/runs/{run_id}/pause", {"expected_version": running["run"]["version"]})
        assert response.status_code == 202 and response.json()["status"] == "PAUSING"
        response = _write(client, csrf, f"/runs/{run_id}/cancel", {"expected_version": response.json()["version"]})
        assert response.status_code == 202 and response.json()["status"] == "CANCELLING"
        assert not scheduler.finish(second, execute_preview(second.work))
        terminal = _snapshot(client, run_id)
        assert terminal["run"]["status"] == "CANCELLED" and not terminal["decisions"]
        assert not scheduler.tick()


@pytest.mark.parametrize("execution", ["synchronous", "interrupted", "streamed", "cancel_stream"])
def test_real_planning_requires_consent_and_does_not_replay_model_requests(web_db, execution, tmp_path):
    settings, sessions = web_db
    calls = []
    materials = {**MATERIALS, "statement": "输入整数 n，输出 n 的平方。", "standard_source": "print(int(input()) ** 2)\n"}
    draft = {"kind": "plan", "allocation": {"total_files": 15, "allocations": [
                 {"category": "boundary", "count": 1}, {"category": "small", "count": 14}]},
             "constraints": {"n": {"type": "int", "min": 1, "max": 100}}, "edge_cases": ["edge_n_min"],
             "special_constraints": [], "evidence": {"n": {"field": "note", "quote": "1 <= n <= 100"}}, "remarks": []}

    def transport(policy, system, user):
        calls.append((policy.model, json.loads(user)))
        return ModelReply(json.dumps(draft), 100, 40)

    first, release = Event(), Event()

    class PausedTransport:
        def __call__(self, policy, system, user):
            raise AssertionError("a streaming transport must only be dispatched once via stream")

        def stream(self, policy, system, user, on_prefix):
            reply = transport(policy, system, user)
            prefix = reply.text[:reply.text.index(', {"category": "small"') + 1]
            on_prefix(prefix)
            first.set()
            assert release.wait(15)
            on_prefix(reply.text)
            return reply

    stream = execution in {"streamed", "cancel_stream"}
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="mock-openai", max_calls=3, max_output_tokens=2048))
    scheduler = PlanningScheduler(sessions, PausedTransport() if stream else transport)
    with (TestClient(create_app(settings), base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(client)
        _login(other, "admin")
        problem_id, conversation_id = _workspace(client, actor, materials=materials)
        config = client.get(f"{PREFIX}/planning-config").json()
        assert config["max_calls"] == 1
        path = f"/conversations/{conversation_id}/planning-runs"
        data = {"input_revision": 1, "config_revision": config["id"], "scope_version": config["scope_version"],
                "goal": "检查规划权限", "acknowledge_external_model": True}
        assert _write(client, actor["csrf_token"], path, {**data, "acknowledge_external_model": False}).status_code == 422
        assert _write(client, actor["csrf_token"], path, {**data, "scope_version": "old"}).status_code == 409
        created = _write(client, actor["csrf_token"], path, data)
        assert created.status_code == 201, created.text
        run_id = UUID(created.json()["id"])
        download = f"{PREFIX}/runs/{run_id}/range.json"
        kit_url = f"{PREFIX}/runs/{run_id}/generation-kit.zip"
        assert PreviewScheduler(sessions).claim() is None
        assert scheduler.tick() and not calls
        waiting = _snapshot(client, run_id)
        answered = _decide(client, actor, run_id, waiting, _gate(waiting), {
            "action": "answer", "answers": {"total_files": 15, "coverage": ["boundary", "small"],
                                              "comparison": "tokens", "note": "1 <= n <= 100", "judge": "standard"},
        })
        assert answered.status_code == 200, answered.text
        assert scheduler.tick() and not scheduler.tick() and not calls
        summary = _snapshot(client, run_id)
        assert summary["planning_usage"] is None and client.get(download).status_code == 404
        allowed = _decide(client, actor, run_id, summary, _gate(summary), {"action": "approve"})
        assert allowed.status_code == 200, allowed.text
        if execution == "interrupted":
            lease = scheduler.claim()
            assert lease and scheduler._begin_send(lease) and not scheduler._begin_send(lease)
            with sessions.begin() as db:
                attempt = db.get(StageAttempt, (run_id, lease.number))
                attempt.expires_at = db.scalar(select(func.clock_timestamp()))
            assert scheduler.recover_expired() == 1
            failed = _snapshot(client, run_id)
            assert failed["run"]["status"] == "FAILED" and failed["planning_usage"]["status"] == "UNKNOWN"
            assert not scheduler.tick() and not calls
            return
        if stream:
            events_url = f"{PREFIX}/runs/{run_id}/events"
            with ThreadPoolExecutor(max_workers=1) as executor:
                worker = executor.submit(scheduler.tick)
                try:
                    assert first.wait(15) and not worker.done()
                    running = _snapshot(client, run_id)
                    progress = {"total_files": 15, "allocations": [{"category": "boundary", "count": 1}]}
                    assert running["planning_draft"] == progress and not running["plans"]
                    assert running["run"]["status"] == "RUNNING" and running["run"]["stage"] == "S2"
                    events = [e for e in client.get(events_url).json() if e["kind"] == "planning.draft"]
                    assert [e["payload"] for e in events] == [{"status": "RUNNING", "stage": "S2",
                        "attempt_no": running["attempts"][-1]["number"], "planning_draft": progress}]
                    assert other.get(events_url).status_code == 404
                    assert other.get(f"{PREFIX}/runs/{run_id}/workflow").status_code == 404
                    assert client.get(kit_url).status_code == 404
                    if execution == "cancel_stream":
                        cancelled = _write(client, actor["csrf_token"], f"/runs/{run_id}/cancel",
                                           {"expected_version": running["run"]["version"]})
                        assert cancelled.status_code == 202
                finally:
                    release.set()
                assert worker.result(timeout=15)
            if execution == "cancel_stream":
                settled = _snapshot(client, run_id)
                assert settled["run"]["status"] == "CANCELLED" and not settled["plans"]
                assert settled["planning_draft"] is None and client.get(kit_url).status_code == 404
                assert len([e for e in client.get(events_url).json() if e["kind"] == "planning.draft"]) == 1
                assert len(calls) == 1 and not scheduler.tick()
                return
        else:
            assert scheduler.tick()
        assert not scheduler.tick()
        assert len(calls) == 1 and "standard_source" not in calls[0][1]
        review = _snapshot(client, run_id)
        assert review["planning_draft"] is None
        assert review["planning_usage"]["output_tokens"] == 40
        assert client.get(PREFIX + "/me/usage").json()["models"] == [
            {"model": "mock-openai", "kind": "plan", "calls": 1, "input_tokens": 100,
             "output_tokens": 40, "total_tokens": 140, "unknown_calls": 0}]
        assert other.get(PREFIX + "/me/usage").json()["totals"]["calls"] == 0
        assert _gate(review)["card"]["next_stage"] is None
        assert client.get(download).status_code == 404
        assert client.get(kit_url).status_code == 404
        updated = {**MATERIALS, "statement": "输出整数 99。", "standard_source": "print(99)\n"}
        revision = _write(client, actor["csrf_token"], f"/problems/{problem_id}/revisions",
                          {"expected_version": 1, "materials": updated})
        assert revision.status_code == 201, revision.text
        accepted = _decide(client, actor, run_id, review, _gate(review), {"action": "approve"})
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["run"]["status"] == "PLAN_READY"
        assert client.get(download).json()["count"] == 15
        assert other.get(download).status_code == 404
        assert other.get(kit_url).status_code == 404
        kit = client.get(kit_url)
        assert kit.status_code == 200
        assert kit.headers["content-type"] == "application/zip"
        assert kit.headers["content-disposition"].startswith("attachment;")
        assert {"private", "no-store"} <= {v.strip() for v in kit.headers["cache-control"].split(",")}
        with ZipFile(BytesIO(kit.content)) as archive:
            assert archive.read("std.py") == materials["standard_source"].encode("utf-8")
            assert json.loads(archive.read("range.json")) == client.get(download).json()
        assert not scheduler.tick() and len(calls) == 1

    kit_path = tmp_path / "download.zip"
    kit_path.write_bytes(kit.content)
    generator = tmp_path / "gen.py"
    generator.write_text("import sys\nprint(1 + int(sys.argv[sys.argv.index('--index') + 1]))\n", encoding="utf-8")
    validator = tmp_path / "validate.py"
    validator.write_text("raise SystemExit(0 if 1 <= int(input()) <= 100 else 1)\n", encoding="utf-8")
    result = run_generation_kit(kit_path, generator, validator, tmp_path / "result")
    report = json.loads((result / "report.json").read_bytes())
    assert (report["run_id"], report["input_revision"], report["plan_revision"]) == (str(run_id), 1, 1)
    assert report["count"] == report["validated_inputs"] == report["standard_outputs"] == 15
    assert report["category_counts"] == {"boundary": 1, "small": 14}
    with ZipFile(result / "data.zip") as data_zip:
        assert len(data_zip.namelist()) == 30
        for number in range(1, 16):
            assert int(data_zip.read(f"{number}.in")) == number
            assert int(data_zip.read(f"{number}.out")) == number ** 2


def test_account_admin_checks_role_and_revokes_existing_sessions(web_db):
    settings, _ = web_db
    with (TestClient(create_app(settings), base_url=ORIGIN) as admin,
          TestClient(create_app(settings), base_url=ORIGIN) as regular):
        assert regular.get(PREFIX + "/admin/usage").status_code == 401
        person, _ = _login(regular)
        operator, _ = _login(admin, "admin")
        body = {"username": "Author2", "password": PASSWORD}
        assert regular.get(PREFIX + "/admin/usage").status_code == 403
        assert _write(regular, person["csrf_token"], "/admin/users", body).status_code == 403
        assert _write(admin, operator["csrf_token"], "/admin/users", {**body, "role": "admin"}).status_code == 422
        created = _write(admin, operator["csrf_token"], "/admin/users", body, key="create-once")
        assert created.status_code == 201
        account = created.json()
        assert account == {"user_id": account["user_id"], "username": "author2", "role": "user", "enabled": True}
        assert _write(admin, operator["csrf_token"], "/admin/users", body, key="create-once").json() == account
        assert _write(admin, operator["csrf_token"], "/admin/users", {**body, "password": PASSWORD + "2"},
                      key="create-once").status_code == 409
        assert _write(admin, operator["csrf_token"], "/admin/users", body).status_code == 409
        bearer, _ = _login(regular, "author2")
        url = f"/admin/users/{account['user_id']}/status"
        assert _write(regular, bearer["csrf_token"], url, {"enabled": False}).status_code == 403
        assert _write(admin, operator["csrf_token"], f"/admin/users/{operator['id']}/status",
                      {"enabled": False}).status_code == 404
        assert _write(admin, operator["csrf_token"], url, {"enabled": False}, key="disable-once").json()["enabled"] is False
        assert regular.get(PREFIX + "/me/usage").status_code == 401
        assert _write(admin, operator["csrf_token"], url, {"enabled": True}).json()["enabled"] is True
        assert _write(admin, operator["csrf_token"], url, {"enabled": False}, key="disable-once").json()["enabled"] is False
        assert regular.get(PREFIX + "/auth/me").status_code == 401
        assert _login(regular, "author2")[0]["role"] == "user"


def test_personal_model_revision_selection_and_usage_are_owner_scoped(web_db):
    settings, sessions = web_db
    zero = dict(calls=0, input_tokens=0, output_tokens=0, total_tokens=0, unknown_calls=0)
    with (TestClient(create_app(settings), base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(client)
        operator, _ = _login(other, "admin")
        _, conversation = _workspace(client, actor)
        with sessions.begin() as db:
            personal = ModelConfigRevision(owner_id=UUID(actor["id"]), provider="openai-compatible",
                                           base_url="https://example.com/v1", encrypted_api_key="fixture",
                                           model="vendor/alpha", max_calls=1, max_output_tokens=4096)
            db.add(personal)
            db.flush()
            platform = ModelConfigRevision(provider="openai", model="public-default", max_calls=1, max_output_tokens=256)
            db.add(platform)
            db.flush()
            other_personal = ModelConfigRevision(owner_id=UUID(operator["id"]), provider="openai-compatible",
                                                base_url="https://other.example.com/v1", encrypted_api_key="fixture",
                                                model="private-gateway", max_calls=1, max_output_tokens=256)
            db.add(other_personal)
        effective = client.get(PREFIX + "/planning-config").json()
        assert (effective["id"], effective["destination"]) == (personal.id, personal.base_url)
        assert other.get(PREFIX + "/planning-config").json()["id"] == other_personal.id
        assert client.get(PREFIX + "/analysis-config").json()["id"] == platform.id
        path = f"/conversations/{conversation}"
        body = {"input_revision": 1, "acknowledge_external_model": True, "config_revision": personal.id}
        for other_id in (platform.id, other_personal.id):
            assert _write(client, actor["csrf_token"], path + "/ask",
                          {**body, "text": "哪个边界？", "config_revision": other_id}).status_code == 409
        plan = {**body, "scope_version": effective["scope_version"], "goal": "覆盖小规模"}
        assert _write(client, actor["csrf_token"], path + "/planning-runs",
                      {**plan, "config_revision": other_personal.id}).status_code == 409
        assert _write(client, actor["csrf_token"], path + "/planning-runs", plan).status_code == 201
        for prompt, input_count, output_count, total_count in (
            ("第一次", 9, 3, None), ("第二次", None, None, 20), ("第三次", 4, None, None),
        ):
            new = _write(client, actor["csrf_token"], path + "/ask", {**body, "text": prompt}).json()
            with sessions.begin() as db:
                turn = db.get(AskTurn, UUID(new["id"]))
                turn.dispatched_at = turn.created_at
                turn.status = "failed"
                turn.input_tokens, turn.output_tokens, turn.total_tokens = input_count, output_count, total_count
        # A pending Ask and a Plan still waiting to be dispatched do not inflate totals.
        assert _write(client, actor["csrf_token"], path + "/ask", {**body, "text": "还在排队"}).status_code == 201
        expected = dict(calls=3, input_tokens=13, output_tokens=3, total_tokens=32, unknown_calls=2)
        mine = client.get(PREFIX + "/me/usage").json()
        assert mine == {"totals": expected, "models": [{"model": "vendor/alpha", "kind": "ask", **expected}]}
        assert other.get(PREFIX + "/me/usage").json() == {"totals": zero, "models": []}
        page = other.get(PREFIX + "/admin/usage?limit=1&offset=1").json()
        assert page == {"total_users": 2, "users": [
            {"user_id": actor["id"], "username": "alice", "role": "user", "enabled": True, **expected}]}
