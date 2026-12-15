"""Decide which pipeline stage a chat message can continue, using only stored materials.

The model sees a short index of what already exists. It does not receive generator or
validator source. Missing pieces are named in the assistant reply; a continuation
action is attached only when the stored record can actually support that stage.
"""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from .ask_intent import continuation_intent, wants_rewrite as intent_wants_rewrite
from .schemas import ChoiceOption, ChoicesBlock

StageName = Literal["plan", "generator", "validator", "pack"]
ORDER: tuple[StageName, ...] = ("plan", "generator", "validator", "pack")
LABELS = {"plan": "数据方案", "generator": "生成器", "validator": "校验器", "pack": "打包数据"}
RESUME_LABELS = {"generator": "继续写生成器", "validator": "继续写校验器", "pack": "继续打包"}
ASKS = {
    "statement": "请先给出题面。",
    "goal": "请先说明这次造数的总组数、要覆盖的类型和比较方式。",
    "plan": "请先确认数据方案：总组数、覆盖类型和比较方式。方案通过之后才能写生成器、校验器或打包。",
    "contract": "题面、输入输出或标程已经和已批准的方案不是同一版。请先说明是按新资料重新规划，还是继续用原来的方案。",
    "language": "请先确认资料语言是 C++ 或 Python。",
    "standard": "请先把标程放到题目资料里，或在下一条消息里贴出标程源码。",
    "generator": "请先让我写生成器，或在资料里贴上生成器源码。校验器和打包都会沿用这份生成器。",
    "validator": "请先让我写校验器，或在资料里贴上校验器源码。",
    "model": "请先在模型设置里配置个人模型，或直接把对应源码贴进资料。",
}
BUSY = "当前还有进行中的步骤。等它结束，或先在对话里暂停，再说从哪一步继续。"
ALL_DONE = "方案、生成器、校验器和数据包都已经有了。若要重做某一步，直接说「重写生成器」「重写校验器」「重新打包」或「重新规划」。"
DONE_HINT = "这一阶段的资料已经在。若要接着往下做，直接说「继续」；若要重做这一步，直接说「重写生成器」「重写校验器」或「重新打包」。"
_SCOPE = ("组", "覆盖", "边界", "随机", "压力", "比较", "严格", "token")
_CONTRACT_KEYS = ("statement", "input_description", "output_description", "standard_source", "language")
_GOAL_LIMIT = 1_500
_REPLY_LIMIT = 60_000


def real_source(text: object) -> bool:
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    return bool(stripped) and "get-data:auto-fill-pending" not in stripped


def same_contract(left: dict | None, right: dict | None) -> bool:
    if not left or not right:
        return False
    return all((left.get(key) or "") == (right.get(key) or "") for key in _CONTRACT_KEYS)


def concrete_goal(text: str | None) -> bool:
    if not isinstance(text, str):
        return False
    folded = " ".join(text.split())
    if len(folded) < 8:
        return False
    if detect_intent(folded) in {"next", "generator", "validator", "pack"} and not any(ch.isdigit() for ch in folded):
        return False
    return any(ch.isdigit() for ch in folded) or any(word in folded for word in _SCOPE)


def detect_intent(question: str) -> str | None:
    """Return plan, generator, validator, pack, next, or None when the message is not a continuation."""
    return continuation_intent(question)


def wants_rewrite(question: str) -> bool:
    return intent_wants_rewrite(question or "")


def stage_index(*, materials: dict, revision: int, question: str, note: str | None = None,
                plan: dict | None = None, auto_fill: bool = False, busy: bool = False,
                pack_done: bool = False) -> dict:
    """Compact, source-free index. `plan` is {groups, goal, contract_ok} or None."""
    language = materials.get("language") if materials.get("language") in {"cpp", "python"} else ""
    present = {
        "statement": bool(str(materials.get("statement") or "").strip()),
        "input_description": bool(str(materials.get("input_description") or "").strip()),
        "output_description": bool(str(materials.get("output_description") or "").strip()),
        "standard": bool(str(materials.get("standard_source") or "").strip()),
        "generator": real_source(materials.get("generator_source")),
        "validator": real_source(materials.get("validator_source")),
        "note": bool(note and note.strip()),
        "plan": False,
        "pack": False,
    }
    goal = _goal(question, note, plan)
    plan_ok = bool(plan) and bool(plan.get("contract_ok", True))
    present["plan"] = plan_ok
    present["pack"] = bool(pack_done) and plan_ok and present["generator"] and present["validator"]
    stale = bool(plan) and not plan_ok
    index = {
        "revision": revision,
        "language": language,
        "present": present,
        "plan_groups": plan.get("groups") if plan_ok and plan else None,
        "goal": goal,
        "auto_fill": bool(auto_fill),
        "busy": bool(busy),
        "plan_stale": stale,
        "open": None,
        "reuse": [],
        "stages": {},
    }
    stages = {}
    for name in ORDER:
        item = _readiness(name, index, stale=stale)
        item["reuse"] = reuse_for(name, index)
        stages[name] = item
    index["stages"] = stages
    opened = next((name for name in ORDER if not _done(name, index)), None)
    index["open"] = opened
    index["reuse"] = stages[opened]["reuse"] if opened else reuse_for("plan", index)
    return index


def reuse_for(stage: str, index: dict) -> list[str]:
    present = index["present"]
    items: list[str] = []
    if present["statement"]:
        items.append(f"资料 V{index['revision']} 的题面")
    if present["input_description"] or present["output_description"]:
        items.append("输入输出说明")
    if present["standard"]:
        items.append("标程")
    if present["note"]:
        items.append("工作区便笺")
    if stage == "plan" and index.get("goal"):
        items.append("已确认的造数目标")
    if stage != "plan" and present["plan"]:
        groups = index.get("plan_groups")
        items.append(f"已批准方案（{groups} 组）" if groups else "已批准方案")
    if stage in {"validator", "pack"} and present["generator"]:
        items.append("已有生成器")
    if stage == "pack" and present["validator"]:
        items.append("已有校验器")
    return items


def continuation_block(entry: str, *, language: str, standard: str, generator: str, validator: str,
                       auto_fill: bool) -> str | None:
    """User-facing refusal when a continuation entry cannot use the stored sources."""
    if language not in {"cpp", "python"}:
        return ASKS["language"]
    if not str(standard or "").strip():
        return ASKS["standard"]
    if entry == "pack":
        if not real_source(generator):
            return ASKS["generator"]
        if not real_source(validator):
            return ASKS["validator"]
        return None
    if entry == "generator":
        return None if auto_fill else ASKS["model"]
    if entry == "validator":
        if not real_source(generator):
            return ASKS["generator"]
        return None if auto_fill else ASKS["model"]
    return "不能从这里继续。"


def apply_intent(question: str, reply: str, choices: ChoicesBlock | None, index: dict) -> tuple[str, ChoicesBlock | None]:
    """Keep, replace, or remove a continuation action. The reply itself carries any reminder."""
    intent = detect_intent(question)
    model_stage = _model_stage(choices)
    if intent is None and model_stage is None:
        return reply, choices
    if index.get("busy"):
        return _append(reply, BUSY), _without_action(choices)

    if intent is None and model_stage == "plan":
        goal = _option_value(choices)
        if goal and (index["stages"]["plan"]["ready"] or concrete_goal(goal)):
            if index.get("plan_stale"):
                reply = _append(reply, ASKS["contract"])
            return reply, choices
        return _append_gap(reply, "plan", index), None
    if intent is None:
        assert model_stage is not None
        if _done(model_stage, index):
            return _append(reply, DONE_HINT), None
        if not index["stages"][model_stage]["ready"]:
            return _append_gap(reply, model_stage, index), None
        return _append(reply, _notice(model_stage, index)), _action(model_stage, index, choices)

    rewrite = wants_rewrite(question)
    stage = _resolve(intent, index, rewrite)
    if stage is None:
        return _append(reply, ALL_DONE), None
    item = index["stages"][stage]
    if stage == "plan" and not item["ready"]:
        goal = index.get("goal") or _option_value(choices)
        if goal and concrete_goal(goal):
            item = {**item, "ready": True, "missing": []}
    if not item["ready"]:
        return _append_gap(reply, stage, index), None
    if rewrite and stage in {"generator", "validator"} and not index.get("auto_fill"):
        forced = {"ready": False, "missing": [{"key": "model", "ask": ASKS["model"]}]}
        return _append_gap(reply, stage, {**index, "stages": {**index["stages"], stage: forced}}), None
    action = _action(stage, index, choices)
    if action is None:
        return _append_gap(reply, stage, index), None
    return _append(reply, _notice(stage, index)), action


def load_stage(db, *, owner_id: UUID, conversation_id: UUID, revision, question: str, note: str | None) -> dict:
    """Build the index from the pinned revision, the latest approved plan, and saved programs."""
    from sqlalchemy import select

    from .auto_programs import can_auto_fill
    from .generation_records import GenerationJob
    from .models import PlanRevision, ProblemRevision, Run
    from .workflow.state import ACTIVE

    plan_run = db.scalar(select(Run).where(
        Run.conversation_id == conversation_id, Run.owner_id == owner_id,
        Run.execution_mode == "planning", Run.status == "PLAN_READY",
    ).order_by(Run.created_at.desc(), Run.id.desc()).limit(1))
    plan = None
    pack_done = False
    materials = dict(revision.materials)
    if plan_run is not None:
        groups = None
        if plan_run.plan_revision is not None:
            record = db.get(PlanRevision, (plan_run.id, plan_run.plan_revision))
            if record is not None and isinstance(record.plan, dict):
                groups = record.plan.get("total_files")
            pack_done = db.scalar(select(GenerationJob.id).where(
                GenerationJob.run_id == plan_run.id, GenerationJob.plan_revision == plan_run.plan_revision,
                GenerationJob.status == "succeeded",
            ).limit(1)) is not None
        bound = db.get(ProblemRevision, (plan_run.problem_id, plan_run.input_revision))
        contract_ok = bound is not None and same_contract(bound.materials, revision.materials)
        if contract_ok and bound is not None:
            for key in ("generator_source", "validator_source"):
                if not real_source(materials.get(key)) and real_source(bound.materials.get(key)):
                    materials[key] = bound.materials[key]
        plan = {"groups": groups, "goal": plan_run.goal, "contract_ok": contract_ok}
    busy = db.scalar(select(Run.id).where(
        Run.conversation_id == conversation_id, Run.status.in_(ACTIVE),
    ).limit(1)) is not None
    return stage_index(
        materials=materials, revision=revision.number, question=question, note=note, plan=plan,
        auto_fill=can_auto_fill(db, owner_id), busy=busy, pack_done=pack_done,
    )


def _goal(question: str, note: str | None, plan: dict | None) -> str | None:
    # A concrete instruction in this message replaces the stored target.
    if concrete_goal(question):
        return _clip(question)
    if note and concrete_goal(note):
        return _clip(note)
    if plan and isinstance(plan.get("goal"), str) and plan["goal"].strip():
        return _clip(plan["goal"])
    return None


def _clip(text: str) -> str:
    folded = " ".join(text.split())
    return folded if len(folded) <= _GOAL_LIMIT else folded[:_GOAL_LIMIT]


def _readiness(stage: StageName, index: dict, *, stale: bool) -> dict:
    present = index["present"]
    missing: list[dict[str, str]] = []
    if not present["statement"]:
        missing.append({"key": "statement", "ask": ASKS["statement"]})
    if stage == "plan":
        if not index.get("goal"):
            missing.append({"key": "goal", "ask": ASKS["goal"]})
    else:
        if not present["plan"]:
            missing.append({"key": "contract" if stale else "plan", "ask": ASKS["contract" if stale else "plan"]})
        if not index["language"]:
            missing.append({"key": "language", "ask": ASKS["language"]})
        if not present["standard"]:
            missing.append({"key": "standard", "ask": ASKS["standard"]})
    if stage == "generator" and not present["generator"] and not index["auto_fill"]:
        missing.append({"key": "model", "ask": ASKS["model"]})
    if stage == "validator":
        if not present["generator"]:
            missing.append({"key": "generator", "ask": ASKS["generator"]})
        elif not present["validator"] and not index["auto_fill"]:
            missing.append({"key": "model", "ask": ASKS["model"]})
    if stage == "pack":
        if not present["generator"]:
            missing.append({"key": "generator", "ask": ASKS["generator"]})
        if not present["validator"]:
            missing.append({"key": "validator", "ask": ASKS["validator"]})
    return {"ready": not missing, "missing": missing}


def _done(stage: str, index: dict) -> bool:
    present = index["present"]
    if stage == "plan":
        return bool(present["plan"])
    if stage == "generator":
        return bool(present["generator"])
    if stage == "validator":
        return bool(present["validator"])
    return bool(present["pack"])


def _resolve(intent: str, index: dict, rewrite: bool) -> str | None:
    if intent == "next":
        return index.get("open")
    if intent not in ORDER:
        return None
    if rewrite or not _done(intent, index):
        return intent
    start = ORDER.index(intent) + 1
    for later in ORDER[start:]:
        if not _done(later, index):
            return later
    return None


def _action(stage: str, index: dict, choices: ChoicesBlock | None) -> ChoicesBlock | None:
    if stage == "plan":
        goal = index.get("goal") or _option_value(choices)
        if not goal or not str(goal).strip():
            return None
        text = str(goal).strip()
        if len(text) > 8_000:
            text = text[:8_000]
        return ChoicesBlock(type="choices", purpose="start", options=[ChoiceOption(label="开始规划", value=text)])
    if stage not in RESUME_LABELS:
        return None
    return ChoicesBlock(type="choices", purpose="resume",
                        options=[ChoiceOption(label=RESUME_LABELS[stage], value=stage)])


def _using(stage: str, index: dict) -> str:
    reuse = reuse_for(stage, index)
    label = LABELS[stage]
    if reuse:
        return f"将沿用{'、'.join(reuse)}，从{label}继续。"
    return f"从{label}继续。"


def _notice(stage: str, index: dict) -> str:
    text = _using(stage, index)
    if stage == "plan" and index.get("plan_stale"):
        return ASKS["contract"] + "\n" + text
    return text


def _append_gap(reply: str, stage: str, index: dict) -> str:
    item = index["stages"][stage]
    reuse = reuse_for(stage, index)
    if item["missing"] and all(gap["ask"] in reply for gap in item["missing"]):
        return reply
    lines = [f"先不进入{LABELS[stage]}。请在下一条消息里补充这些："]
    lines.extend(gap["ask"] for gap in item["missing"])
    if reuse:
        lines.append("这些已经有了，补充之后会继续用：" + "、".join(reuse) + "。")
    return _append(reply, "\n".join(lines))


def _append(reply: str, extra: str) -> str:
    if not extra or extra in reply:
        return reply
    combined = reply.rstrip() + "\n\n" + extra
    if len(combined.encode("utf-8")) > _REPLY_LIMIT:
        return reply
    return combined


def _without_action(choices: ChoicesBlock | None) -> ChoicesBlock | None:
    if choices is not None and choices.purpose in {"start", "resume"}:
        return None
    return choices


def _model_stage(choices: ChoicesBlock | None) -> str | None:
    if choices is None:
        return None
    if choices.purpose == "start":
        return "plan"
    if choices.purpose == "resume":
        return choices.options[0].value
    return None


def _option_value(choices: ChoicesBlock | None) -> str | None:
    if choices is None or not choices.options:
        return None
    text = choices.options[0].value.strip()
    return text or None


