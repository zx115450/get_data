import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("sqlalchemy")
from server.web import ask_worker
from server.web.app import create_app
from server.web.ask import _start_offset
from server.web.ask_choices import CHOICES_MARKER
from server.web.ask_worker import AskWorker
from server.web.models import AskTurn, ModelConfigRevision, User
from server.web.security import SESSION_COOKIE
from test_web_postgres import ORIGIN, PREFIX, _login, _workspace, _write, web_db


@pytest.mark.parametrize(("query", "expected"), [
    ("0", (0, False)), ("65536", (65536, False)), ("65537", (0, True)), ("-1", (0, True)),
    ("９", (0, True)), ("", (0, True)),
])
def test_turn_cursor_bounds_and_header_precedence(query, expected):
    turn = uuid4()
    assert _start_offset(turn, query, None) == expected
    assert _start_offset(turn, query, f"{turn}:12") == (12, False)
    assert _start_offset(turn, query, f"{uuid4()}:12") == (0, True)


def _events(wire):
    result = []
    for frame in wire.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.splitlines() if ": " in line)
        if "event" in fields:
            result.append((fields["event"], fields.get("id"), json.loads(fields["data"])))
    return result


def _prepare(client, sessions):
    with sessions.begin() as db:
        config = ModelConfigRevision(provider="openai", model="cursor-fixture", max_calls=1, max_output_tokens=500)
        db.add(config)
        db.flush()
        config_id = config.id
    actor, _ = _login(client)
    _, conversation = _workspace(client, actor)
    base = f"/conversations/{conversation}"
    result = _write(client, actor["csrf_token"], base + "/ask", {
        "text": "比较这些边界", "input_revision": 1, "config_revision": config_id,
        "acknowledge_external_model": True,
    })
    assert result.status_code == 201, result.text
    turn_id = result.json()["id"]
    return actor, PREFIX + base, turn_id, f"{PREFIX}{base}/ask/{turn_id}/stream"


async def _stream(app, url, cookie, *, last_id=None, disconnect_at_delta=False, on_open=None):
    headers = [(b"cookie", (SESSION_COOKIE + "=" + cookie).encode())]
    if last_id is not None:
        headers.append((b"last-event-id", last_id.encode()))
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
             "method": "GET", "scheme": "https", "path": url, "query_string": b"after=0", "headers": headers}
    disconnected = asyncio.Event()
    frames = []

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            if on_open:
                on_open()
        else:
            frame = message.get("body", b"").decode()
            frames.append(frame)
            if disconnect_at_delta and "event: delta" in frame:
                disconnected.set()

    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return "".join(frames)


def test_live_unicode_resume_and_terminal_payload_size(web_db, record_property):
    settings, sessions = web_db
    prefix = "边🙂e\u0301" * 2048
    suffix = "继续。"
    body = prefix + suffix
    choices = {"type": "choices", "purpose": "clarify", "options": [
        {"label": "最小", "value": "选最小值"}, {"label": "最大", "value": "选最大值"}]}
    release = Event()
    calls = []

    def model(request):
        calls.append(request.model)
        yield prefix
        assert release.wait(10)
        yield suffix + CHOICES_MARKER + json.dumps(choices, ensure_ascii=False)

    app = create_app(settings)
    worker = AskWorker(sessions, model)
    with TestClient(app, base_url=ORIGIN) as client:
        _, base, turn_id, url = _prepare(client, sessions)
        cookie = client.cookies.get(SESSION_COOKIE)
        with ThreadPoolExecutor(max_workers=1) as executor:
            job = executor.submit(worker.tick)
            try:
                initial = _events(asyncio.run(_stream(app, url, cookie, disconnect_at_delta=True)))
                cursor = f"{turn_id}:{len(prefix)}"
                assert initial == [("delta", cursor, {"start": 0, "end": len(prefix), "text": prefix})]
                assert not job.done()
                resumed = asyncio.run(_stream(app, url, cookie, last_id=cursor, on_open=release.set))
            finally:
                release.set()
            assert job.result()
        final_id = f"{turn_id}:{len(body)}"
        answer = client.get(base + "/messages").json()[-1]
        done = {"seq": answer["seq"], "created_at": answer["created_at"], "end": len(body), "choices": choices}
        assert answer["blocks"] == [{"type": "text", "markdown": body}, choices]
        assert _events(resumed) == [("delta", final_id, {"text": suffix, "start": len(prefix), "end": len(body)}),
                                    ("done", None, done)]
        assert _events(client.get(url, params={"after": len(body)}).text) == [("done", None, done)]
        fresh = _events(client.get(url, params={"after": 0}).text)
        assert fresh[0] == ("delta", final_id, {"text": body, "start": 0, "end": len(body)})
        for wrong_id in (f"{uuid4()}:1", f"{turn_id}:{len(body) + 1}", "invalid"):
            reset = _events(client.get(url, params={"after": 0}, headers={"Last-Event-ID": wrong_id}).text)
            assert reset == [("reset", f"{turn_id}:0", {}), *fresh]
        legacy = client.get(url, headers={"Last-Event-ID": cursor})
        assert _events(legacy.text) == [("delta", None, {"text": body}), ("done", None, {"message": answer})]
        record_property("legacy_reconnect_bytes", len(legacy.content))
        record_property("resumed_reconnect_bytes", len(resumed.encode()))
        assert len(resumed.encode()) < len(legacy.content) // 50
        assert not worker.tick() and calls == ["cursor-fixture"]


def test_failed_tail_remains_resumable_and_owner_scoped(web_db, monkeypatch):
    settings, sessions = web_db
    # Both chunks arrive in the same coalescing window before the stream fails.
    monkeypatch.setattr(ask_worker, "monotonic", lambda: 42)

    def model(_):
        yield "甲🙂"
        yield "乙" + CHOICES_MARKER + '{"private":"footer"}'
        raise RuntimeError("private provider details")

    worker = AskWorker(sessions, model)
    with TestClient(create_app(settings), base_url=ORIGIN) as client, TestClient(create_app(settings), base_url=ORIGIN) as other:
        actor, _, turn_id, url = _prepare(client, sessions)
        assert worker.tick() and not worker.tick()
        with sessions() as db:
            failed = db.get(AskTurn, UUID(turn_id))
            assert failed.status == "failed" and failed.assistant_seq is None and failed.draft_text == "甲🙂乙"
        replay = client.get(url, params={"after": 2})
        events = _events(replay.text)
        assert events[0] == ("delta", f"{turn_id}:3", {"text": "乙", "start": 2, "end": 3})
        assert events[1][0] == "failed" and events[1][2]["code"] == "ASK_INTERRUPTED"
        assert all(private not in replay.text for private in ("private", CHOICES_MARKER, "甲🙂"))
        assert len(_events(client.get(url, params={"after": 3}).text)) == 1
        _login(other, "admin")
        assert other.get(url, params={"after": 3}).status_code == 404
        with sessions.begin() as db:
            db.get(User, UUID(actor["id"])).enabled = False
        assert client.get(url, params={"after": 3}).status_code == 401
