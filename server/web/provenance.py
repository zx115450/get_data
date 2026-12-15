"""Read-only receipts for the prompt and public guide passages used at dispatch."""
import hashlib
import json
from collections import defaultdict
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select, union_all
from sqlalchemy.dialects.postgresql import insert

from knowledge import guide_search
from .http import Actor, Db, not_found
from .models import AskTurn, ModelConfigRevision, PlanningCall, PublicGuideVersion, Run

router = APIRouter(tags=["provenance"])


def _historical_candidates(db, payload):
    queries = []
    for source, prefix in guide_search.cited_versions(payload):
        try:
            current, _ = guide_search.source_document(source)
        except KeyError:
            current = None
        if current is not None and current.startswith(prefix):
            # Current matching passages were checked already. Never infer a colliding older version.
            continue
        queries.append(select(PublicGuideVersion.source, PublicGuideVersion.revision, PublicGuideVersion.document)
                       .where(PublicGuideVersion.source == source, PublicGuideVersion.revision.startswith(prefix)).limit(2))
    if not queries:
        return
    matches = defaultdict(list)
    for row in db.execute(union_all(*queries)):
        matches[row.source, row.revision[:12]].append(row)
    for group in matches.values():
        if len(group) == 1:
            row = group[0]
            yield from guide_search.document_passages(row.source, row.revision, row.document)


def capture(db, system: str, user_json: str) -> tuple[str, list[str]]:
    payload = json.loads(user_json)
    passages = guide_search.verified_passages(payload)
    for source, revision in sorted({(p.source, p.revision) for p in passages}):
        current, document = guide_search.source_document(source)
        if current != revision:
            raise ValueError("Packaged guide version changed during dispatch")
        db.execute(insert(PublicGuideVersion).values(source=source, revision=revision, document=document)
                   .on_conflict_do_nothing(index_elements=["source", "revision"]))
    passages.extend(guide_search.verified_passages(payload, _historical_candidates(db, payload)))
    return hashlib.sha256(system.encode("utf-8")).hexdigest(), [p.reference for p in passages]


class Receipt(BaseModel):
    config_revision: int
    model: str
    prompt_revision: str | None
    knowledge_refs: list[str] | None


def _ask_receipt(scope, conversation_id, actor, db):
    row = db.execute(select(AskTurn.config_revision, ModelConfigRevision.model, AskTurn.prompt_revision, AskTurn.knowledge_refs)
                     .join(ModelConfigRevision, ModelConfigRevision.id == AskTurn.config_revision)
                     .where(scope, AskTurn.owner_id == actor.id, AskTurn.conversation_id == conversation_id,
                            AskTurn.dispatched_at.is_not(None))).mappings().one_or_none()
    if row is None:
        raise not_found()
    return Receipt.model_validate(row)


@router.get("/conversations/{conversation_id}/ask/{turn_id}/provenance", response_model=Receipt)
def ask_receipt(conversation_id: UUID, turn_id: UUID, actor: Actor, db: Db):
    return _ask_receipt(AskTurn.id == turn_id, conversation_id, actor, db)


@router.get("/conversations/{conversation_id}/messages/{seq}/provenance", response_model=Receipt)
def reply_receipt(conversation_id: UUID, seq: int, actor: Actor, db: Db):
    if not 1 <= seq <= 2**63 - 1:
        raise not_found()
    return _ask_receipt(AskTurn.assistant_seq == seq, conversation_id, actor, db)


@router.get("/runs/{run_id}/provenance", response_model=Receipt)
def plan_receipt(run_id: UUID, actor: Actor, db: Db):
    row = db.execute(select(Run.config_revision, ModelConfigRevision.model, PlanningCall.prompt_revision, PlanningCall.knowledge_refs)
                     .join(ModelConfigRevision, ModelConfigRevision.id == Run.config_revision)
                     .join(PlanningCall, PlanningCall.run_id == Run.id)
                     .where(Run.id == run_id, Run.owner_id == actor.id,
                            PlanningCall.status.in_(("SENDING", "RETURNED", "UNKNOWN")))).mappings().one_or_none()
    if row is None:
        raise not_found()
    return Receipt.model_validate(row)
