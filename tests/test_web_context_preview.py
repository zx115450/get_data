"""The local preview and the queued worker must agree on every selected input."""
import json

import pytest

pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from server.web import ask_prompt
from server.web.stage_dossier import stage_index
from server.web.app import create_app
from server.web.ask_worker import AskWorker
from server.web.models import AskTurn, IdempotencyRecord, Message, ModelConfigRevision
from test_web_postgres import MATERIALS, ORIGIN, PREFIX, _login, _workspace, _write, web_db


def test_local_preview_matches_worker_after_whole_turn_budgeting(web_db, monkeypatch):
    settings, sessions = web_db
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="local-test", max_calls=1, max_output_tokens=512))
    calls = []

    def transport(request):
        calls.append((request.instructions, request.user_input))
        yield "答复 " + str(len(calls))

    def counts():
        with sessions() as db:
            return tuple(db.scalar(select(func.count()).select_from(model))
                         for model in (AskTurn, Message, IdempotencyRecord))

    worker = AskWorker(sessions, transport)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        csrf = actor["csrf_token"]
        materials = {**MATERIALS, "input_description": "整数 n", "output_description": "输出 n。"}
        _, conversation = _workspace(client, actor, materials)
        path = f"/conversations/{conversation}"
        note = "优先检查零和负数。📝"
        assert _write(client, csrf, path + "/revisions/1/context",
                      {"text": note, "expected_version": 0}).status_code == 200
        assert _write(client, csrf, path + "/messages", {"text": "PRIVATE-NOTE"}).status_code == 201
        authorization = {"config_revision": client.get(PREFIX + "/planning-config").json()["id"],
                         "acknowledge_external_model": True, "input_revision": 1}
        for previous in ("很早的讨论。" * 100, "最近的提问"):
            assert _write(client, csrf, path + "/ask", {**authorization, "text": previous}).status_code == 201
            assert worker.tick()

        question = "请给出测试目标。"
        body = {"input_revision": 1, "text": question}
        url = PREFIX + path + "/ask/context-preview"
        headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        before = counts()
        usage = client.get(PREFIX + "/me/usage")
        assert usage.status_code == 200
        assert client.post(url, headers={"Origin": ORIGIN}, json=body).status_code == 403
        plain = client.post(url, headers=headers, json=body).json()
        assert plain["workspace_context"] is None and plain["workspace_context_version"] is None
        assert [pair["answer"] for pair in plain["history"]] == ["答复 1", "答复 2"]
        assert plain["budget_bytes"] == 65536
        no_history = client.post(url, headers=headers, json={**body, "include_history": False}).json()
        assert no_history["history"] == []

        projected = [{"role": "user", "content": "最近的提问"}, {"role": "assistant", "content": "答复 2"}]
        # The exact boundary must include the newest pair and exclude the older pair in its entirety.
        index = stage_index(materials=materials, revision=1, question=question, note=note)
        instructions, payload = ask_prompt.build_ask_input(
            materials, projected, question, workspace_context=note, stage=index)
        budget = len((instructions + payload).encode("utf-8"))
        monkeypatch.setattr(ask_prompt, "MAX_ASK_PROMPT_BYTES", budget)
        selection = {**body, "workspace_context_version": 1}
        result = client.post(url, headers=headers, json=selection)
        assert result.status_code == 200
        preview = result.json()
        assert preview["workspace_context_version"] == preview["input_revision"] == 1
        assert preview["workspace_context"] == note and preview["question"] == question
        assert preview["history"] == [{"question": "最近的提问", "answer": "答复 2"}]
        assert preview["used_bytes"] == preview["budget_bytes"] == budget
        assert set(preview["materials"]) == {"statement", "input_description", "output_description"}
        assert "print(42)" not in result.text and "PRIVATE-NOTE" not in result.text
        oversized = client.post(url, headers=headers, json={**selection, "text": "超过预算" * 500})
        assert oversized.status_code == 422 and oversized.json()["error"]["code"] == "ASK_INPUT_INVALID"
        assert counts() == before and len(calls) == 2 and client.get(PREFIX + "/me/usage").json() == usage.json()

        queued = _write(client, csrf, path + "/ask", {**selection, **authorization, "preview_digest": preview["preview_digest"]})
        assert queued.status_code == 201
        assert _write(client, csrf, path + "/revisions/1/context",
                      {"text": "下一次再用。", "expected_version": 1}).status_code == 200
        stale = client.post(url, headers=headers, json=selection)
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "WORKSPACE_CONTEXT_CHANGED"
        assert worker.tick()
        sent_instructions, sent_payload = calls[-1]
        assert ask_prompt.ask_input_digest(sent_instructions, sent_payload) == preview["preview_digest"]
        assert len((sent_instructions + sent_payload).encode("utf-8")) == preview["used_bytes"]
        sent = json.loads(sent_payload)
        assert sent["materials"] == preview["materials"]
        assert sent["history"] == projected
        assert sent["workspace_context"] == preview["workspace_context"]
        assert sent["question"] == preview["question"]
        assert sent["stage"] == index
        assert sent["intent_hint"]["name"]


def test_context_preview_is_owner_and_revision_scoped(web_db):
    settings, _ = web_db
    with (TestClient(create_app(settings), base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(client)
        problem, conversation = _workspace(client, actor)
        path = f"/conversations/{conversation}/ask/context-preview"
        body = {"text": "核对", "input_revision": 1}
        stranger, _ = _login(other, "admin")
        assert _write(other, stranger["csrf_token"], path, body).status_code == 404
        assert _write(client, actor["csrf_token"], f"/problems/{problem}/revisions",
                      {"expected_version": 1, "materials": {**MATERIALS, "statement": "新题面"}}).status_code == 201
        outdated = _write(client, actor["csrf_token"], path, body)
        assert outdated.status_code == 409 and outdated.json()["error"]["code"] == "VERSION_CONFLICT"
        # Preview is available even with only the default non-Ask fixture model configured.
        current = _write(client, actor["csrf_token"], path, {**body, "input_revision": 2})
        assert current.status_code == 200 and current.json()["materials"]["statement"] == "新题面"


def test_queued_ask_detects_prompt_deployment_before_sending(web_db, monkeypatch):
    settings, sessions = web_db
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="test-prompt-change", max_calls=1, max_output_tokens=256))
    requests = []
    worker = AskWorker(sessions, requests.append)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation = _workspace(client, actor)
        path = f"/conversations/{conversation}/ask"
        body = {"text": "给出边界", "input_revision": 1, "acknowledge_external_model": True,
                "config_revision": client.get(PREFIX + "/planning-config").json()["id"]}
        submitted = _write(client, actor["csrf_token"], path, body)
        assert submitted.status_code == 201
        monkeypatch.setattr(ask_prompt, "ASK_INSTRUCTIONS", ask_prompt.ASK_INSTRUCTIONS + "\n新部署的模板")
        assert worker.tick() and not requests
        with sessions() as db:
            turn = db.scalars(select(AskTurn)).one()
            assert turn.authorized_input_digest and turn.prompt_revision is None and turn.dispatched_at is None
            assert turn.status == "failed" and turn.error_code == "ASK_CONTEXT_CHANGED"
        assert client.get(PREFIX + "/me/usage").json()["totals"]["calls"] == 0


def test_digest_binds_the_exact_two_utf8_fields():
    assert ask_prompt.ask_input_digest("甲", "乙丙") != ask_prompt.ask_input_digest("甲乙", "丙")
    assert ask_prompt.ask_input_digest("甲\0", "乙") != ask_prompt.ask_input_digest("甲", "\0乙")


def test_completed_ask_in_another_tab_requires_new_preview_only_for_changed_inputs(web_db):
    settings, sessions = web_db
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="local-test", max_calls=1, max_output_tokens=512))
    sent = []

    def transport(request):
        sent.append((request.instructions, request.user_input))
        yield "补充答复"

    def counts():
        with sessions() as db:
            return tuple(db.scalar(select(func.count()).select_from(model))
                         for model in (AskTurn, Message, IdempotencyRecord))

    worker = AskWorker(sessions, transport)
    with (TestClient(create_app(settings), base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as tab):
        actor, _ = _login(client)
        tab.cookies.update(client.cookies)
        csrf = actor["csrf_token"]
        _, conversation = _workspace(client, actor)
        path = f"/conversations/{conversation}/ask"
        body = {"text": "下一步怎样规划？", "input_revision": 1}
        authorization = {"config_revision": client.get(PREFIX + "/planning-config").json()["id"],
                         "acknowledge_external_model": True}
        preview = _write(client, csrf, path + "/context-preview", body).json()
        without = _write(client, csrf, path + "/context-preview", {**body, "include_history": False}).json()
        assert preview["preview_digest"] == without["preview_digest"]  # Both have empty histories at this point.
        assert _write(tab, csrf, path, {**body, **authorization, "text": "来自另一标签页"}).status_code == 201
        assert worker.tick()
        before = counts()
        stale = _write(client, csrf, path, {**body, **authorization, "preview_digest": preview["preview_digest"]}, key="retry")
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "ASK_CONTEXT_CHANGED"
        for bad in ("a" * 63, "A" * 64, "z" * 64, "a" * 64 + "\n", 123):
            invalid = _write(client, csrf, path, {**body, **authorization, "preview_digest": bad})
            assert invalid.status_code == 422
        assert counts() == before and len(sent) == 1 and not worker.tick()

        attached = {**body, **authorization, "include_history": False, "preview_digest": without["preview_digest"]}
        first = _write(client, csrf, path, attached, key="retry")
        assert first.status_code == 201 and worker.tick()
        assert ask_prompt.ask_input_digest(*sent[-1]) == without["preview_digest"]
        assert json.loads(sent[-1][1])["history"] == []
        assert _write(client, csrf, path, attached, key="retry").json()["id"] == first.json()["id"]
        assert not worker.tick()
        fresh = _write(client, csrf, path + "/context-preview", body).json()
        assert fresh["preview_digest"] != preview["preview_digest"] and len(fresh["history"]) == 2
        assert _write(client, csrf, path, {**body, **authorization, "preview_digest": fresh["preview_digest"]}).status_code == 201
        assert worker.tick() and ask_prompt.ask_input_digest(*sent[-1]) == fresh["preview_digest"]
