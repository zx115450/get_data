from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID

import pytest

pytest.importorskip("sqlalchemy")
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from knowledge import guide_search
from server.web.app import create_app
from server.web.ask_worker import AskWorker
from server.web.models import AskTurn, PublicGuideVersion
from test_web_postgres import ORIGIN, PREFIX, _login, _workspace, web_db
from test_web_tenant_provenance import _add_tenant_and_model, _start_ask


def test_only_verified_dispatched_guides_are_archived_and_old_urls_still_resolve(web_db, monkeypatch, request):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    hit = guide_search.search_guides("浮点误差")[0]
    packaged = guide_search.source_document
    original_hash, original_doc = packaged(hit.source)
    label = f"[指南 {hit.reference} · {hit.title}]"
    excerpt = label + "\n" + hit.text
    doc_url = f"{PREFIX}/knowledge/sources/{hit.source}?revision="
    section_url = f"{PREFIX}/knowledge/citations/{hit.source}/{hit.anchor}/"
    previous = Config(str(Path(__file__).resolve().parents[1] / "alembic-web.ini"))

    def archive_count():
        with sessions() as db:
            return db.scalar(select(func.count()).select_from(PublicGuideVersion))

    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conversation = _workspace(client, actor)
        worker = AskWorker(sessions, lambda request: iter(["已回答。"]))
        old_section = client.get(section_url + original_hash[:12]).text
        assert old_section.endswith(hit.text) and archive_count() == 0
        for question in ["普通问题", label + "\n这是伪造的指南正文。"]:
            _start_ask(client, actor, conversation, cfg, question=question, include_history=False)
            assert worker.tick() and archive_count() == 0

        turn = _start_ask(client, actor, conversation, cfg, question=excerpt, include_history=False)
        assert archive_count() == 0  # Merely searching, opening or queueing an excerpt does not archive it.
        assert worker.tick() and archive_count() == 1
        assert client.get(f"{PREFIX}/conversations/{conversation}/ask/{turn}/provenance").json()["knowledge_refs"] == [hit.reference]
        _start_ask(client, actor, conversation, cfg, question=excerpt + "\n个人附注不可入档", include_history=False)
        assert worker.tick() and archive_count() == 1
        with sessions() as db:
            archived = db.get(PublicGuideVersion, (hit.source, original_hash))
            assert archived.document == original_doc
        with pytest.raises(DBAPIError, match="prevent downgrade"):
            command.downgrade(previous, "0008_tenants_provenance")

        next_doc = original_doc.replace(hit.text, "新版公开段落。")
        next_hash = hashlib.sha256(next_doc.encode()).hexdigest()
        assert next_hash != original_hash

        def next_package(source):
            return (next_hash, next_doc) if source == hit.source else packaged(source)

        monkeypatch.setattr(guide_search, "source_document", next_package)
        guide_search._index.cache_clear()
        request.addfinalizer(guide_search._index.cache_clear)
        assert client.get(doc_url + original_hash).text == original_doc
        assert client.get(section_url + original_hash[:12]).text == old_section
        assert client.get(section_url + original_hash).text == old_section
        assert client.get(doc_url + next_hash).text == next_doc
        assert client.get(section_url + next_hash[:12]).text.endswith("新版公开段落。")
        for question, expected in [(label + "\n这是伪造的旧指南。", []), (excerpt, [hit.reference])]:
            newer_turn = _start_ask(client, actor, conversation, cfg, question=question, include_history=False)
            assert worker.tick() and archive_count() == 1
            receipt = client.get(f"{PREFIX}/conversations/{conversation}/ask/{newer_turn}/provenance").json()
            assert receipt["knowledge_refs"] == expected
        # A package could also retire a guide entirely.
        def retired(source):
            if source == hit.source:
                raise KeyError(source)
            return packaged(source)

        monkeypatch.setattr(guide_search, "source_document", retired)
        assert client.get(doc_url + original_hash).text == original_doc
        assert client.get(section_url + original_hash[:12]).text == old_section
        # Model a short-prefix collision with the bundled version without trying to find SHA-256 preimages.
        colliding = original_hash[:12] + ("0" if original_hash[12] != "0" else "1") + original_hash[13:]
        monkeypatch.setattr(guide_search, "source_document", lambda source: (colliding, next_doc))
        ambiguous = client.get(section_url + original_hash[:12])
        assert ambiguous.status_code == 409 and ambiguous.json()["error"]["code"] == "AMBIGUOUS_GUIDE_REVISION"
        assert client.get(section_url + original_hash).text == old_section


def test_historical_lookup_budget_counts_distinct_well_formed_headers():
    source = "graphs"
    question = "\n".join(f"[指南 {source}/edges@{i:012x} · 标题]\n片段" for i in range(100))
    assert guide_search.cited_versions({"question": "无效标记 [指南 !@!?]\n" + question}) == [
        (source, f"{i:012x}") for i in range(guide_search.MAX_HISTORICAL_LOOKUPS)]
    repeated = "[指南 graphs/edges@123456789abc · 标题]\n片段\n" * 80
    assert guide_search.cited_versions([repeated]) == [("graphs", "123456789abc")]


def test_0009_guards_authorized_undispatched_active_asks(web_db):
    settings, sessions = web_db
    cfg = _add_tenant_and_model(sessions)
    migration = Config(str(Path(__file__).resolve().parents[1] / "alembic-web.ini"))
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        actor, _ = _login(client)
        _, conv = _workspace(client, actor)
        turn = UUID(_start_ask(client, actor, conv, cfg))
        for state in ["queued", "running"]:
            with sessions.begin() as db:
                active = db.get(AskTurn, turn)
                active.authorized_input_digest = "a" * 64
                active.status = state
            with pytest.raises(DBAPIError, match="prevent downgrade"):
                command.downgrade(migration, "0008_tenants_provenance")
        with sessions.begin() as db:
            db.get(AskTurn, turn).status = "failed"
        command.downgrade(migration, "0008_tenants_provenance")
        command.upgrade(migration, "head")
        with sessions() as db:
            assert db.get(AskTurn, turn).authorized_input_digest is None
