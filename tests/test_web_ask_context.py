import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

pytest.importorskip("sqlalchemy")

from server.web import ask_prompt
from server.web.app import create_app
from server.web.ask import NewAsk
from server.web.ask_context import ask_input
from server.web.ask_worker import AskWorker
from server.web.models import IdempotencyRecord, ModelConfigRevision
from server.web.security import content_digest
from test_web_postgres import MATERIALS, ORIGIN, PREFIX, _login, _workspace, _write, web_db


def test_selected_note_is_whole_and_takes_precedence_over_optional_history_budget(monkeypatch):
    materials = {"statement": "输入一个数。", "standard_source": "PRIVATE SOURCE"}
    note = "  已确认的范围是 1 ≤ n ≤ 42。\n保留引号与空格：“边界”。  "
    newest = [{"role": "user", "content": "只考虑整数"}, {"role": "assistant", "content": "好的。"}]
    question = "请核对计划。"
    instructions, encoded = ask_prompt.build_ask_input(materials, newest, question, workspace_context=note)
    assert "只作参考资料" in instructions and "冲突" in instructions
    payload = json.loads(encoded)
    assert payload["workspace_context"] == note
    assert "PRIVATE SOURCE" not in encoded
    limit = len((instructions + encoded).encode())
    monkeypatch.setattr(ask_prompt, "MAX_ASK_PROMPT_BYTES", limit)
    older = [{"role": "user", "content": "旧" * 300}, {"role": "assistant", "content": "旧回答"}]
    assert ask_prompt.build_ask_input(materials, older + newest, question, workspace_context=note) == (instructions, encoded)
    with pytest.raises(ValueError, match="输入上限"):
        ask_prompt.build_ask_input(materials, [], question, workspace_context=note + "另" * 300)

    # Turning history off must not query earlier turns even during preview.
    old_instructions, plain = ask_input(None, None, SimpleNamespace(materials=materials, number=1), None, question,
                                        include_history=False)
    assert old_instructions == ask_prompt.ASK_INSTRUCTIONS
    plain_payload = json.loads(plain)
    assert plain_payload["materials"] == {
        "statement": "输入一个数。", "input_description": "", "output_description": "",
    }
    assert plain_payload["history"] == []
    assert plain_payload["question"] == question
    assert plain_payload["intent_hint"]["name"] in {
        "qa", "plan_draft", "unknown", "start_plan", "resume_stage", "edit_materials", "clarify",
        "edit_standard", "status", "list_packs", "download_pack", "export_markdown", "explain_error",
    }


def test_legacy_idempotency_payload_and_strict_context_choices():
    legacy = {"text": "问题", "input_revision": 1, "config_revision": 2, "acknowledge_external_model": True}
    assert NewAsk(**legacy).model_dump(mode="json") == legacy
    assert NewAsk(**legacy, workspace_context_version=None, include_history=True).model_dump(mode="json") == legacy
    choices = {"workspace_context_version": 1, "include_history": False}
    assert NewAsk(**legacy, **choices).model_dump(mode="json") == {**legacy, **choices}
    for invalid in ({"workspace_context_version": 0}, {"workspace_context_version": True},
                    {"workspace_context_version": "1"}, {"include_history": 0}, {"include_history": "false"}):
        with pytest.raises(ValidationError):
            NewAsk(**legacy, **invalid)


def test_worker_uses_queued_note_revision_and_history_choice_after_edit_clear_and_material_change(web_db):
    settings, sessions = web_db
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="fixture", max_calls=1, max_output_tokens=300))
    calls = []

    def transport(request):
        calls.append(json.loads(request.user_input))
        yield "同版讨论答复"

    worker = AskWorker(sessions, transport)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        csrf = actor["csrf_token"]
        problem, cid = _workspace(client, actor)
        path = "/conversations/" + cid
        other = _write(client, csrf, "/conversations", {"title": "另一个会话", "problem_id": problem}).json()["id"]
        other_path = "/conversations/" + other

        def save(base, revision, expected, text):
            result = _write(client, csrf, f"{base}/revisions/{revision}/context", {"expected_version": expected, "text": text})
            assert result.status_code == 200, result.text
            return result.json()["version"]

        assert save(path, 1, 0, "本会话：1 <= n <= 42") == save(other_path, 1, 0, "其他会话的私有便笺") == 1
        assert _write(client, csrf, path + "/messages", {"text": "不发送的普通备注"}).status_code == 201
        body = {"text": "上轮问题", "config_revision": client.get(PREFIX + "/planning-config").json()["id"],
                "input_revision": 1, "acknowledge_external_model": True}
        first = _write(client, csrf, path + "/ask", body, key="legacy")
        assert first.status_code == 201 and worker.tick()
        assert "workspace_context" not in calls[0] and calls[0]["history"] == []
        with sessions() as db:
            old = db.get(IdempotencyRecord, (UUID(actor["id"]), "create_ask", "legacy"))
            assert old.digest == content_digest({"path": PREFIX + path + "/ask", "body": body})
        again = _write(client, csrf, path + "/ask", {**body, "workspace_context_version": None, "include_history": True},
                       key="legacy")
        assert again.json()["id"] == first.json()["id"]
        for option in ({"workspace_context_version": 1}, {"include_history": False}):
            conflict = _write(client, csrf, path + "/ask", {**body, **option}, key="legacy")
            assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

        attached = {**body, "text": "只看我选择的资料", "workspace_context_version": 1, "include_history": False}
        queued = _write(client, csrf, path + "/ask", attached, key="frozen")
        assert queued.status_code == 201 and queued.json()["workspace_context_version"] == 1
        assert queued.json()["include_history"] is False
        assert save(path, 1, 1, "更新后的便笺") == 2 and save(path, 1, 2, "") == 3
        assert _write(client, csrf, path + "/ask", attached, key="frozen").json()["id"] == queued.json()["id"]
        for version in (1, 2, 3, 4):
            stale = _write(client, csrf, path + "/ask", {**attached, "workspace_context_version": version})
            assert stale.status_code == 409 and stale.json()["error"]["code"] == "WORKSPACE_CONTEXT_CHANGED"
        changed = _write(client, csrf, f"/problems/{problem}/revisions", {
            "expected_version": 1, "materials": {**MATERIALS, "statement": "新版题面"}})
        assert changed.status_code == 201
        assert worker.tick() and not worker.tick()
        assert calls[1]["workspace_context"] == "本会话：1 <= n <= 42"
        assert calls[1]["materials"]["statement"] == MATERIALS["statement"]
        assert calls[1]["history"] == []
        latest = client.get(PREFIX + path + "/ask/latest").json()
        assert latest["status"] == "completed" and latest["workspace_context_version"] == 1 and not latest["include_history"]

        # Neither the old material revision nor another conversation's same-numbered note is eligible.
        v2 = {**body, "input_revision": 2, "text": "新版问题"}
        assert save(other_path, 2, 0, "另一个会话新版私有便笺") == 1
        missing = _write(client, csrf, path + "/ask", {**v2, "workspace_context_version": 1})
        assert missing.status_code == 409 and missing.json()["error"]["code"] == "WORKSPACE_CONTEXT_CHANGED"
        assert _write(client, csrf, path + "/ask", v2).status_code == 201 and worker.tick()
        assert "workspace_context" not in calls[2] and calls[2]["history"] == []
        assert calls[2]["materials"]["statement"] == "新版题面"
        assert save(path, 2, 0, "本会话新版便笺") == 1
        assert _write(client, csrf, path + "/ask", {**v2, "workspace_context_version": 1}).status_code == 201 and worker.tick()
        assert calls[3]["workspace_context"] == "本会话新版便笺"
        assert calls[3]["history"] == [{"role": "user", "content": "新版问题"}, {"role": "assistant", "content": "同版讨论答复"}]
        for excluded in ("print(42)", "不发送的普通备注", "其他会话的私有便笺", "另一个会话新版私有便笺", "更新后的便笺"):
            assert excluded not in json.dumps(calls, ensure_ascii=False)
