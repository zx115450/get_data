from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from .ask_prompt import MAX_ASK_HISTORY_TURNS, build_ask_input
from .http import WebError
from .models import AskTurn, Conversation, Message, ProblemRevision
from .tools.loop import AskToolLoop
from .workspace_context import read_context


def resolve_workspace_context(db: Session, owner_id: UUID, conversation_id: UUID, input_revision: int,
                              requested_version: int | None) -> str | None:
    if requested_version is None:
        return None
    current = read_context(db, owner_id, conversation_id, input_revision)
    if current is None or current.version != requested_version or not current.text.strip():
        raise WebError(409, "WORKSPACE_CONTEXT_CHANGED", "所选协作便笺已变更或清空，请重新读取并确认。")
    return current.text


def _history(db: Session, owner_id: UUID, conversation_id: UUID, revision: int, user_seq: int | None):
    eligible = [AskTurn.conversation_id == conversation_id, AskTurn.owner_id == owner_id,
                AskTurn.input_revision == revision, AskTurn.status == "completed"]
    if user_seq is not None:
        eligible.append(AskTurn.user_seq < user_seq)
    cache = db.info.get("context_cache")
    if cache is not None and cache.available:
        pairs = db.execute(select(AskTurn.user_seq, AskTurn.assistant_seq).where(*eligible)
                           .order_by(AskTurn.user_seq.desc()).limit(MAX_ASK_HISTORY_TURNS)).all()
        keys = {seq: f"history:{owner_id}:{conversation_id}:{revision}:{seq}" for pair in pairs for seq in pair}

        def load(seqs):
            return dict(db.execute(select(Message.seq, Message.blocks[0]["markdown"].as_string())
                                   .where(Message.conversation_id == conversation_id, Message.seq.in_(seqs))).all())

        texts = cache.read_texts(keys, load)
        return [{"role": role, "content": texts[seq]} for pair in reversed(pairs)
                for role, seq in zip(("user", "assistant"), pair)]

    prompt, reply = aliased(Message), aliased(Message)
    query = (
        select(prompt.blocks[0]["markdown"].as_string(), reply.blocks[0]["markdown"].as_string()).select_from(AskTurn)
        .join(prompt, (prompt.conversation_id == AskTurn.conversation_id) & (prompt.seq == AskTurn.user_seq))
        .join(reply, (reply.conversation_id == AskTurn.conversation_id) & (reply.seq == AskTurn.assistant_seq))
        .where(*eligible)
        .order_by(AskTurn.user_seq.desc()).limit(MAX_ASK_HISTORY_TURNS)
    )
    history = []
    for question, answer in reversed(db.execute(query).all()):
        history.extend(({"role": "user", "content": question}, {"role": "assistant", "content": answer}))
    return history


def ask_input(db: Session, conversation_id: UUID, revision: ProblemRevision, user_seq: int | None, question: str, *,
              owner_id: UUID | None = None,
              workspace_context: str | None = None, include_history: bool = True,
              tool_loop: AskToolLoop = "off") -> tuple[str, str]:
    """Project the authorized context. A preview with no user sequence includes all recent completed Ask pairs."""
    if include_history and owner_id is None:
        owner_id = db.scalar(select(Conversation.owner_id).where(Conversation.id == conversation_id))
    history = _history(db, owner_id, conversation_id, revision.number, user_seq) if include_history else []
    stage = None
    packs = None
    failure = None
    export = None
    tool_results = None
    if db is not None and owner_id is not None:
        from .ask_intent import classify_ask_intent
        from .tools import ToolContext, run_read_loop

        # Intent name for the tool plan is text-stable without stage; build_ask_input
        # reclassifies with stage for the final intent_hint (target_stage etc.).
        intent = classify_ask_intent(question, stage=None)
        ctx = ToolContext(
            db=db,
            owner_id=owner_id,
            conversation_id=conversation_id,
            revision=revision,
            question=question,
            note=workspace_context,
        )
        stage, packs, failure, export, tool_results = run_read_loop(ctx, intent.name, mode=tool_loop)
    return build_ask_input(
        revision.materials, history, question,
        workspace_context=workspace_context, stage=stage, packs=packs,
        tool_results=tool_results, failure=failure, export=export,
    )
