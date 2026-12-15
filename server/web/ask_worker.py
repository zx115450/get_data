"""At-most-once Ask dispatch. Provider calls run outside database transactions."""
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from datetime import timedelta
from time import monotonic
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import defer

from .ask_choices import AskChoiceStream
from .ask_context import ask_input
from .ask_prompt import ask_input_digest
from .ask_transport import AskInterrupted, AskRequest, OpenAIAskTransport
from .chat_stream import ANSWER_MARK, THINK_MARK
from .models import AskTurn, Conversation, Message, ModelConfigRevision, ProblemRevision, User
from .schemas import ChoicesBlock
from .provenance import capture
from .stage_dossier import apply_intent, load_stage
from .workflow.planning import Policy
from .workspace import append_message
from .workspace_context import read_context

TURN_LIFETIME = timedelta(minutes=3)


class AskWorker:
    def __init__(self, sessions, transport: Callable[[AskRequest], Iterable[str]] | None = None, *, settings=None):
        self.sessions = sessions
        self.transport = transport
        self.settings = settings

    def _claim(self) -> UUID | None:
        with self.sessions.begin() as db:
            db.execute(update(AskTurn).where(AskTurn.status == "running", AskTurn.deadline <= func.now())
                       .values(status="failed", error_code="ASK_INTERRUPTED", finished_at=func.clock_timestamp()))
            turn = db.scalar(select(AskTurn).where(AskTurn.status == "queued")
                             .order_by(AskTurn.created_at, AskTurn.id).limit(1).with_for_update(skip_locked=True))
            if turn is None:
                return None
            turn.status = "running"
            turn.claimed_at = db.scalar(select(func.clock_timestamp()))
            turn.deadline = turn.claimed_at + TURN_LIFETIME
            return turn.id

    def _active(self, db, turn_id) -> AskTurn:
        turn = db.scalar(select(AskTurn).options(defer(AskTurn.draft_text)).join(User, User.id == AskTurn.owner_id)
                         .where(AskTurn.id == turn_id, AskTurn.status == "running",
                                AskTurn.deadline > func.now(), User.enabled.is_(True))
                         .with_for_update(of=AskTurn))
        if turn is None:
            raise AskInterrupted
        return turn

    def _request(self, turn_id) -> AskRequest:
        with self.sessions.begin() as db:
            turn = self._active(db, turn_id)
            config = db.get(ModelConfigRevision, turn.config_revision)
            policy = Policy.from_revision(config, turn.owner_id)
            revision = db.get(ProblemRevision, (turn.problem_id, turn.input_revision))
            question = db.get(Message, (turn.conversation_id, turn.user_seq))
            context = None
            if turn.workspace_context_version is not None:
                note = read_context(db, turn.owner_id, turn.conversation_id, turn.input_revision, turn.workspace_context_version)
                if note is None or not note.text.strip():
                    raise AskInterrupted
                context = note.text
            instructions, user_input = ask_input(
                db, turn.conversation_id, revision, turn.user_seq,
                question.blocks[0]["markdown"], owner_id=turn.owner_id, workspace_context=context,
                include_history=turn.include_history,
                tool_loop=getattr(self.settings, "ask_tool_loop", "off") if self.settings else "off",
            )
            if turn.authorized_input_digest is not None and ask_input_digest(instructions, user_input) != turn.authorized_input_digest:
                raise AskInterrupted("ASK_CONTEXT_CHANGED")
            return AskRequest(policy.model, policy.max_output_tokens, instructions, user_input,
                              config.id, turn.owner_id, personal=policy.personal)

    def _begin_send(self, turn_id, work: AskRequest) -> None:
        with self.sessions.begin() as db:
            turn = self._active(db, turn_id)
            if turn.dispatched_at is not None:
                raise AskInterrupted
            turn.dispatched_at = db.scalar(select(func.now()))
            turn.prompt_revision, turn.knowledge_refs = capture(db, work.instructions, work.user_input)

    def _publish(self, turn_id, suffix: str, *, final_text: str | None = None,
                 choices: ChoicesBlock | None = None, thinking: str | None = None, usage=None) -> None:
        with self.sessions.begin() as db:
            turn = self._active(db, turn_id)
            if final_text is not None:
                final_text, choices, suffix = _finish_reply(db, turn, suffix, final_text, choices)
            if suffix:
                turn.draft_text = AskTurn.draft_text + suffix
            if final_text is not None:
                if usage is not None:
                    for key, value in usage.known().items():
                        setattr(turn, key, value)
                db.scalar(select(Conversation.id).where(Conversation.id == turn.conversation_id).with_for_update())
                message = append_message(db, turn.conversation_id, "assistant", final_text, choices=choices,
                                         thinking=thinking)
                turn.assistant_seq = message.seq
                turn.status = "completed"
                turn.finished_at = func.clock_timestamp()

    def tick(self) -> bool:
        turn_id = self._claim()
        if turn_id is None:
            return False
        work = None
        draft = ""
        answer = ""
        think = ""
        published = 0
        try:
            work = self._request(turn_id)
            parser = AskChoiceStream()
            deadline = monotonic() + TURN_LIFETIME.total_seconds()
            last_flush = None
            with ExitStack() as stack:
                transport = self.transport
                if transport is None:
                    from .provider_client import revision_client

                    client = stack.enter_context(revision_client(self.sessions, work.config_revision, work.owner_id,
                                                                 self.settings, task_id=turn_id))
                    transport = OpenAIAskTransport(client)
                self._begin_send(turn_id, work)
                stream = iter(transport(work))
                if close := getattr(stream, "close", None):
                    stack.callback(close)
                for token in stream:
                    now = monotonic()
                    if now >= deadline:
                        raise AskInterrupted
                    if token.startswith(THINK_MARK):
                        think += token[len(THINK_MARK):]
                        piece = token
                    else:
                        body = token[len(ANSWER_MARK):] if token.startswith(ANSWER_MARK) else token
                        visible = parser.feed(body)
                        if not visible:
                            continue
                        answer += visible
                        piece = (ANSWER_MARK + visible) if think else visible
                    draft += piece
                    if last_flush is None or now - last_flush >= 0.05:
                        self._publish(turn_id, draft[published:])
                        published = len(draft)
                        last_flush = now

            tail, choices = parser.finish()
            if tail:
                answer += tail
                draft += (ANSWER_MARK + tail) if think else tail
            if not answer.strip():
                raise AskInterrupted("ASK_EMPTY_REPLY")
            self._publish(turn_id, draft[published:], final_text=answer, choices=choices,
                          thinking=think, usage=work.usage)
        except Exception as error:
            # A claimed turn is never automatically sent again, including after an uncertain disconnect.
            code = error.code if isinstance(error, AskInterrupted) else "ASK_INTERRUPTED"
            with self.sessions.begin() as db:
                if len(draft) > published:
                    try:
                        turn = self._active(db, turn_id)
                    except AskInterrupted:
                        pass
                    else:
                        # Persist buffered public text once even if a preceding commit was uncertain.
                        turn.draft_text = draft
                if work is not None and (counts := work.usage.known()):
                    db.execute(update(AskTurn).where(AskTurn.id == turn_id, AskTurn.dispatched_at.is_not(None))
                               .values(**counts))
                db.execute(update(AskTurn).where(AskTurn.id == turn_id, AskTurn.status == "running")
                           .values(status="failed", error_code=code, finished_at=func.clock_timestamp()))
        return True


def _finish_reply(db, turn, suffix: str, final_text: str, choices: ChoicesBlock | None):
    """Append a materials reminder and keep the streamed draft aligned with the stored reply."""
    question = db.get(Message, (turn.conversation_id, turn.user_seq))
    text = question.blocks[0].get("markdown", "") if question is not None and question.blocks else ""
    note = None
    if turn.workspace_context_version is not None:
        saved = read_context(db, turn.owner_id, turn.conversation_id, turn.input_revision,
                             turn.workspace_context_version)
        note = saved.text if saved is not None else None
    revision = db.get(ProblemRevision, (turn.problem_id, turn.input_revision))
    if revision is None or not text.strip():
        return final_text, choices, suffix
    index = load_stage(db, owner_id=turn.owner_id, conversation_id=turn.conversation_id, revision=revision,
                       question=text, note=note)
    updated, choices = apply_intent(text, final_text, choices, index)
    if updated.startswith(final_text) and len(updated) > len(final_text):
        growth = updated[len(final_text):]
        mark = ANSWER_MARK if THINK_MARK in ((turn.draft_text or "") + suffix) else ""
        suffix += mark + growth
    return updated, choices, suffix
