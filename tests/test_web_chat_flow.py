from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from fastapi.testclient import TestClient
from sqlalchemy import insert

from server.web.app import create_app
from server.web.ask_worker import AskWorker
from server.web.models import Message, ModelConfigRevision
from server.web.planning_worker import serve_queues
from server.web.workflow.planning import ModelReply
from server.web.workflow.scheduler import PlanningScheduler
from test_web_postgres import ORIGIN, PREFIX, _decide, _gate, _login, _snapshot, _workspace, _write, web_db


def test_history_opens_at_latest_messages_and_paginates_during_new_writes(web_db):
    settings, sessions = web_db
    with (TestClient(create_app(settings), base_url=ORIGIN) as client,
          TestClient(create_app(settings), base_url=ORIGIN) as other):
        actor, _ = _login(client)
        _, conversation = _workspace(client, actor)
        url = f"{PREFIX}/conversations/{conversation}/message-window"
        assert client.get(url).json() == {"messages": [], "has_older": False}
        with sessions.begin() as db:
            db.execute(insert(Message), [
                dict(conversation_id=UUID(conversation), seq=i, role="user", blocks=[{"type": "text", "markdown": f"第{i}条"}])
                for i in range(1, 206)])
        page = client.get(url).json()
        assert [row["seq"] for row in page["messages"]] == list(range(166, 206))
        assert page["has_older"]
        assert _write(client, actor["csrf_token"], f"/conversations/{conversation}/messages",
                      {"text": "翻页期间的新消息"}).status_code == 201
        middle = client.get(url, params={"before": 166, "limit": 100}).json()
        assert [row["seq"] for row in middle["messages"]] == list(range(66, 166))
        assert middle["has_older"]
        first = client.get(url, params={"before": 66, "limit": 65}).json()
        assert [row["seq"] for row in first["messages"]] == list(range(1, 66))
        assert not first["has_older"]
        assert client.get(url, params={"before": 1}).json() == {"messages": [], "has_older": False}
        for invalid in ({"before": -1}, {"limit": 101}, {"limit": 0}):
            assert client.get(url, params=invalid).status_code == 422
        forward = client.get(f"{PREFIX}/conversations/{conversation}/messages?after=204&limit=2").json()
        assert [row["seq"] for row in forward] == [205, 206]
        assert other.get(url).status_code == 401
        _login(other, "admin")
        assert other.get(url).status_code == 404


def test_live_ask_completes_while_planner_is_awaiting_provider(web_db):
    settings, sessions = web_db
    plan_started, release_plan, plan_finished, ask_completed, stop = (Event() for _ in range(5))
    with sessions.begin() as db:
        db.add(ModelConfigRevision(provider="openai", model="fixture", max_calls=1, max_output_tokens=512))

    def delayed_plan(policy, system, prompt):
        plan_started.set()
        try:
            assert release_plan.wait(12)
            return ModelReply('{"kind":"blocked","questions":["请说明数据范围。"]}', 20, 10)
        finally:
            plan_finished.set()

    planner = PlanningScheduler(sessions, delayed_plan)
    ask = AskWorker(sessions, lambda request: iter(["先检查最小合法输入。"]))

    def ask_tick():
        worked = ask.tick()
        if worked:
            ask_completed.set()
        return worked

    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation = _workspace(client, actor)
        base = f"/conversations/{conversation}"
        config = client.get(PREFIX + "/planning-config").json()
        consent = {"config_revision": config["id"], "input_revision": 1, "acknowledge_external_model": True}
        new_run = _write(client, actor["csrf_token"], base + "/planning-runs",
                         {**consent, "goal": "覆盖边界", "scope_version": config["scope_version"]})
        assert new_run.status_code == 201
        run_id = UUID(new_run.json()["id"])
        assert planner.tick()
        snapshot = _snapshot(client, run_id)
        assert _decide(client, actor, run_id, snapshot, _gate(snapshot), {
            "action": "answer", "answers": {"total_files": 15, "coverage": ["boundary"],
            "comparison": "tokens", "note": "1 <= n <= 100", "judge": "standard"}}).status_code == 200
        assert planner.tick()
        snapshot = _snapshot(client, run_id)
        assert _decide(client, actor, run_id, snapshot, _gate(snapshot), {"action": "approve"}).status_code == 200
        with ThreadPoolExecutor(max_workers=1) as executor:
            worker = executor.submit(serve_queues, planner.tick, ask_tick, stop)
            try:
                assert plan_started.wait(8)
                posted = _write(client, actor["csrf_token"], base + "/ask", {**consent, "text": "能先讨论边界吗？"})
                assert posted.status_code == 201
                assert ask_completed.wait(8)
                assert not plan_finished.is_set()
                assert client.get(PREFIX + base + "/ask/latest").json()["status"] == "completed"
            finally:
                stop.set()
                release_plan.set()
            worker.result(timeout=8)
        assert client.get(PREFIX + "/me/usage").json()["totals"]["calls"] == 2
