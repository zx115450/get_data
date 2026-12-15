from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from server.web.app import create_app
from server.web.models import IdempotencyRecord, PersonalMemory
from test_web_postgres import ORIGIN, PREFIX, _login, _workspace, _write, web_db

PATH = "/me/memories"


def test_crud_forget_and_replay_do_not_retain_the_memory_in_receipts(web_db):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client, TestClient(create_app(settings), base_url=ORIGIN) as admin:
        assert client.get(PREFIX + PATH).status_code == 401
        actor, _ = _login(client)
        other, _ = _login(admin, "admin")
        csrf = actor["csrf_token"]
        private = "private-note-as-retry-key"
        body = {"category": "preference", "text": private}
        assert client.post(PREFIX + PATH, headers={"Origin": ORIGIN}, json=body).status_code == 403
        assert _write(client, csrf, PATH, {**body, "owner_id": other["id"]}).status_code == 422
        saved = _write(client, csrf, PATH, body, key=private)
        assert saved.status_code == 201
        record = saved.json()
        assert record == {"id": record["id"], "version": 1}
        path = PATH + "/" + record["id"]
        assert client.get(PREFIX + path).json()["text"] == private
        assert admin.get(PREFIX + PATH).json() == {"items": [], "next_before": None}
        assert admin.get(PREFIX + path).status_code == 404
        assert _write(admin, other["csrf_token"], path, {**body, "expected_version": 1}).status_code == 404
        assert _write(admin, other["csrf_token"], path + "/forget", {"expected_version": 1}).status_code == 404
        edit = {"expected_version": 1, "category": "knowledge", "text": "更正后的机密内容"}
        updated = _write(client, csrf, path, edit, key="edit")
        assert updated.json() == {"id": record["id"], "version": 2}
        assert _write(client, csrf, path, {**edit, "text": "changed"}, key="edit").json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        assert _write(client, csrf, path + "/forget", {"expected_version": 1}).json()["error"]["code"] == "VERSION_CONFLICT"
        assert _write(client, csrf, path + "/forget", {"expected_version": 2}, key="forget").json() == updated.json()
        assert _write(client, csrf, path + "/forget", {"expected_version": 2}, key="forget").json() == updated.json()
        assert _write(client, csrf, PATH, body, key=private).json() == record
        assert _write(client, csrf, path, edit, key="edit").json() == updated.json()
        assert client.get(PREFIX + path).status_code == 404
        assert client.get(PREFIX + PATH).json()["items"] == []
    with sessions() as db:
        assert db.scalar(select(PersonalMemory.id)) is None
        receipts = db.scalars(select(IdempotencyRecord).where(IdempotencyRecord.operation.in_(
            ("create_memory", "edit_memory", "forget_memory")))).all()
        assert len(receipts) == 3
        for row in receipts:
            assert set(row.response) == {"id", "version"}
            assert not any(s in repr((row.key, row.digest, row.response)) for s in (private, edit["text"]))


def test_category_pagination_survives_removed_anchor_and_does_not_mix_accounts(web_db):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client, TestClient(create_app(settings), base_url=ORIGIN) as admin:
        alice, _ = _login(client)
        bob, _ = _login(admin, "admin")
        csrf = alice["csrf_token"]
        kinds = ["preference", "behavior", "knowledge", "preference", "preference"]
        for i, category in enumerate(kinds):
            assert _write(client, csrf, PATH, {"category": category, "text": str(i)}).status_code == 201
        assert _write(admin, bob["csrf_token"], PATH, {"category": "preference", "text": "foreign"}).status_code == 201
        # Equal sort timestamps require the UUID tie-breaker on every page.
        with sessions.begin() as db:
            db.execute(update(PersonalMemory).values(created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
        full = client.get(PREFIX + PATH, params={"category": "preference"}).json()["items"]
        assert len(full) == 3 and {r["category"] for r in full} == {"preference"}
        assert "foreign" not in {r["text"] for r in full}
        first = client.get(PREFIX + PATH, params={"category": "preference", "limit": 2}).json()
        assert first["items"] == full[:2] and first["next_before"]
        anchor = first["items"][-1]
        assert _write(client, csrf, PATH + "/" + anchor["id"] + "/forget", {"expected_version": 1}).status_code == 200
        assert _write(client, csrf, PATH, {"category": "preference", "text": "newer"}).status_code == 201
        last = client.get(PREFIX + PATH, params={"category": "preference", "limit": 2, "before": first["next_before"]}).json()
        assert last == {"items": full[2:], "next_before": None}
        foreign = admin.get(PREFIX + PATH, params={"before": first["next_before"]}).json()["items"]
        assert all(r["text"] == "foreign" for r in foreign)
        for query in ({"before": "invalid"}, {"category": "unknown"}, {"limit": 101}):
            assert client.get(PREFIX + PATH, params=query).status_code == 422


def test_optimistic_concurrent_edits_and_explicit_context_selection(web_db):
    settings, _ = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        csrf = actor["csrf_token"]
        secret = "记忆不应自动进入模型🙂"
        body = {"category": "behavior", "text": secret}
        record = _write(client, csrf, PATH, body).json()
        path = PATH + "/" + record["id"]
        for invalid in ("", " \n ", "a\x00b", "🙂" * 2401):
            assert _write(client, csrf, PATH, {**body, "text": invalid}).status_code == 422
        assert _write(client, csrf, PATH, {**body, "text": "🙂" * 2400}).status_code == 201
        _, conversation = _workspace(client, actor)
        preview = f"/conversations/{conversation}/ask/context-preview"
        ask = {"text": "请解释题意", "input_revision": 1}
        automatic = _write(client, csrf, preview, ask)
        assert automatic.status_code == 200 and secret not in automatic.text
        note = f"/conversations/{conversation}/revisions/1/context"
        version = _write(client, csrf, note, {"expected_version": 0, "text": secret}).json()["version"]
        assert secret not in _write(client, csrf, preview, ask).text
        assert _write(client, csrf, preview, {**ask, "workspace_context_version": version}).json()["workspace_context"] == secret
        barrier = Barrier(3, timeout=10)

        def submit(key):
            barrier.wait()
            return _write(client, csrf, path, {"category": "behavior", "text": key, "expected_version": 1}, key=key)

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(submit, ["first", "first", "second"]))
        assert results[0].status_code == results[1].status_code
        assert {r.status_code for r in results} == {200, 409}
        current = client.get(PREFIX + path).json()
        assert current["version"] == 2 and current["text"] in {"first", "second"}
