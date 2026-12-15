from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest

pytest.importorskip("sqlalchemy")
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from server.web.app import create_app
from server.web.models import AskTurn, ModelConfigRevision, WorkspaceContextRevision
from test_web_postgres import MATERIALS, ORIGIN, PREFIX, _login, _workspace, _write, web_db


def _path(conversation, revision=1):
    return f"/conversations/{conversation}/revisions/{revision}/context"


def test_context_revisions_are_private_clearable_and_scoped_to_the_materials(web_db):
    settings, sessions = web_db
    empty = {"version": 0, "text": ""}
    with TestClient(create_app(settings), base_url=ORIGIN) as alice, TestClient(create_app(settings), base_url=ORIGIN) as admin:
        actor, _ = _login(alice)
        other, _ = _login(admin, "admin")
        csrf = actor["csrf_token"]
        problem, conversation = _workspace(alice, actor)
        another = _write(alice, csrf, "/conversations", {"problem_id": problem, "title": "另一会话"}).json()["id"]
        path = _path(conversation)
        assert alice.get(PREFIX + path).json() == empty
        assert alice.get(PREFIX + _path(conversation, 2)).status_code == 404
        note = "🙂" * 2398 + "\n "
        body = {"expected_version": 0, "text": note}
        saved = _write(alice, csrf, path, body, key="first")
        assert saved.status_code == 200 and saved.json() == {"version": 1, "text": note}
        assert alice.get(PREFIX + path).json() == saved.json()
        assert alice.get(PREFIX + _path(another)).json() == empty
        assert admin.get(PREFIX + path).status_code == 404
        assert _write(admin, other["csrf_token"], path, {"expected_version": 1, "text": ""}).status_code == 404
        for invalid in ({"expected_version": 1, "text": note + "x"}, {"expected_version": True, "text": ""},
                        {"expected_version": 1, "text": "a\x00b"}):
            assert _write(alice, csrf, path, invalid).status_code == 422
        cleared = _write(alice, csrf, path, {"expected_version": 1, "text": ""})
        assert cleared.json() == {"version": 2, "text": ""}
        assert _write(alice, csrf, path, body, key="first").json() == saved.json()
        assert _write(alice, csrf, path, {**body, "text": "changed"}, key="first").status_code == 409
        assert _write(alice, csrf, path, {"expected_version": 1, "text": "stale"}).status_code == 409
        assert _write(alice, csrf, f"/problems/{problem}/revisions", {
            "expected_version": 1, "materials": {**MATERIALS, "statement": "修订题面"},
        }).status_code == 201
        assert _write(alice, csrf, path, {"expected_version": 2, "text": "old"}).status_code == 409
        new = _path(conversation, 2)
        assert alice.get(PREFIX + path).json() == cleared.json()
        assert alice.get(PREFIX + new).json() == empty
        assert _write(alice, csrf, new, {"expected_version": 0, "text": "第 2 版题面"}).json()["version"] == 1
    with sessions() as db:
        first = db.get(WorkspaceContextRevision, (UUID(conversation), 1, 1))
        assert first.text == note
    for statement in (update(WorkspaceContextRevision).values(text="changed"), delete(WorkspaceContextRevision)):
        with pytest.raises(IntegrityError), sessions.begin() as db:
            db.execute(statement.where(WorkspaceContextRevision.conversation_id == UUID(conversation)))
    with pytest.raises(IntegrityError), sessions.begin() as db:
        db.add(WorkspaceContextRevision(conversation_id=UUID(conversation), problem_id=UUID(problem), owner_id=UUID(other["id"]),
                                        input_revision=1, version=3, text="foreign"))


def test_concurrent_edits_have_one_winner_and_replays_return_the_original_version(web_db):
    settings, sessions = web_db
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation = _workspace(client, actor)
        path = _path(conversation)
        barrier = Barrier(3, timeout=10)

        def submit(key):
            barrier.wait()
            return _write(client, actor["csrf_token"], path, {"expected_version": 0, "text": key}, key=key)

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(submit, ["one", "one", "other"]))
        assert results[0].status_code == results[1].status_code
        assert {r.status_code for r in results} == {200, 409}
        receipt = next(r.json() for r in results if r.status_code == 200)
        assert receipt["version"] == 1 and receipt == client.get(PREFIX + path).json()
        assert _write(client, actor["csrf_token"], path, {"expected_version": 0, "text": receipt["text"]},
                      key=receipt["text"]).json() == receipt
    with sessions() as db:
        assert db.scalars(select(WorkspaceContextRevision.version)).all() == [1]


def test_existing_ask_migrates_and_cannot_reference_another_conversations_context(web_db):
    settings, sessions = web_db
    migration = Config(str(Path(__file__).resolve().parents[1] / "alembic-web.ini"))
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        problem, conversation = _workspace(client, actor)
        csrf = actor["csrf_token"]
        other = _write(client, csrf, "/conversations", {"problem_id": problem, "title": "独立会话"}).json()["id"]
        seq = _write(client, csrf, f"/conversations/{conversation}/messages", {"text": "旧版队列"}).json()["seq"]
        command.downgrade(migration, "0005_personal_providers")
        turn = uuid4()
        with sessions.begin() as db:
            config = db.scalar(select(ModelConfigRevision.id))
            db.execute(text("""INSERT INTO ask_turns
                (id, owner_id, problem_id, input_revision, conversation_id, config_revision, user_seq, status)
                VALUES (:id, :owner, :problem, 1, :conversation, :config, :seq, 'queued')"""),
                       {"id": turn, "owner": UUID(actor["id"]), "problem": UUID(problem),
                        "conversation": UUID(conversation), "config": config, "seq": seq})
        command.upgrade(migration, "head")
        with sessions() as db:
            old = db.get(AskTurn, turn)
            assert old.workspace_context_version is None and old.include_history is True
        assert _write(client, csrf, _path(other), {"expected_version": 0, "text": "另一会话"}).status_code == 200
        with pytest.raises(IntegrityError), sessions.begin() as db:
            db.get(AskTurn, turn).workspace_context_version = 1
        assert _write(client, csrf, _path(conversation), {"expected_version": 0, "text": "原始版本"}).status_code == 200
        with sessions.begin() as db:
            db.get(AskTurn, turn).workspace_context_version = 1
        assert _write(client, csrf, _path(conversation), {"expected_version": 1, "text": "已更正"}).status_code == 200
        assert _write(client, csrf, f"/problems/{problem}/revisions", {
            "expected_version": 1, "materials": {**MATERIALS, "statement": "新修订"},
        }).status_code == 201
        with pytest.raises(IntegrityError), sessions.begin() as db:
            db.get(AskTurn, turn).input_revision = 2
        with sessions() as db:
            old = db.get(AskTurn, turn)
            original = db.get(WorkspaceContextRevision, (old.conversation_id, old.input_revision, old.workspace_context_version))
            assert original.text == "原始版本"
