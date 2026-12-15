"""Search an allowlisted, read-only guide corpus without sending the query to a model."""
from typing import Annotated

from fastapi import APIRouter, Path, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from knowledge import guide_search
from .http import Actor, Db, WebError, not_found
from .models import PublicGuideVersion
from .schemas import Input, Title

router = APIRouter(tags=["knowledge"])


class Search(Input):
    query: Title
    limit: int = Field(default=3, strict=True, ge=1, le=5)


class Citation(BaseModel):
    source: str
    revision: str
    document: str
    anchor: str
    title: str
    text: str


@router.post("/knowledge/search", response_model=list[Citation])
def search(body: Search, actor: Actor):
    return guide_search.search_guides(body.query, body.limit)


def _document(db, source: str, revision: str) -> str:
    try:
        packaged = guide_search.source_document(source)
    except KeyError:
        packaged = None
    if len(revision) == 12:
        matches = set(db.scalars(select(PublicGuideVersion.revision).where(
            PublicGuideVersion.source == source, PublicGuideVersion.revision.startswith(revision),
        ).limit(2)))
        if packaged and packaged[0].startswith(revision):
            matches.add(packaged[0])
        if len(matches) > 1:
            raise WebError(409, "AMBIGUOUS_GUIDE_REVISION", "该指南有多个版本与短标识相符，请使用完整版本标识。")
        if matches:
            revision = matches.pop()
    if packaged and packaged[0] == revision:
        return packaged[1]
    stored = db.get(PublicGuideVersion, (source, revision))
    if stored is not None:
        return stored.document
    if packaged is None:
        raise not_found()
    raise WebError(409, "SOURCE_CHANGED", "当前指南与指定版本不同，未找到该版本的原文。")


@router.get("/knowledge/sources/{source}", response_class=PlainTextResponse)
def read_source(source: str, revision: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")], actor: Actor, db: Db):
    return _document(db, source, revision)


@router.get("/knowledge/citations/{source}/{anchor}/{revision}", response_class=PlainTextResponse)
def read_citation(source: str, anchor: str, revision: Annotated[str, Path(pattern=r"^(?:[0-9a-f]{12}|[0-9a-f]{64})$")],
                  actor: Actor, db: Db):
    document = _document(db, source, revision)
    for passage in guide_search.document_passages(source, revision, document):
        if passage.anchor == anchor:
            return document.partition("\n")[0] + "\n\n" + passage.title + "\n\n" + passage.text
    raise not_found()
