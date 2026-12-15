"""Rule-based Ask intent classification for prompt hints and continuation gates.

The classifier is deterministic: create_ask and the Ask worker must see the same
intent_hint for the same question and stage index so authorized digests match.
Final start/resume actions still go through stage_dossier.apply_intent.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

IntentName = Literal[
    "qa",
    "clarify",
    "plan_draft",
    "start_plan",
    "resume_stage",
    "edit_materials",
    "edit_standard",
    "status",
    "list_packs",
    "download_pack",
    "export_markdown",
    "explain_error",
    "unknown",
]
Continuation = Literal["plan", "generator", "validator", "pack", "next"]
MaterialField = Literal["statement", "input_description", "output_description"]

_BARE_CONTINUE = {
    "继续", "接着", "下一步", "继续下一步", "接着做", "继续做", "往下", "继续往下",
    "请继续", "那继续", "好继续", "继续吧", "接着吧", "继续写", "接着写",
    "然后呢", "接下来呢", "下一阶段",
}
_HOLD_CONTINUE = (
    "不要继续", "别继续", "先别继续", "先不要继续", "不用继续", "先别往下", "先不要往下",
)
_ASKING = ("什么", "为什么", "怎么", "如何", "是否", "哪", "几")
_START = (
    "开始造数", "开始规划", "开跑", "创建规划", "按这个生成", "开始生成",
    "可以开始了", "开始吧", "出方案", "做方案", "规划一下", "给我出方案",
)
_CONTINUE = ("继续", "接着", "往后", "下一步", "然后", "接下来", "往下")
_WRITE = ("开始写", "帮我写", "写一下", "补写", "写下")
_REWRITE = ("重写", "重新写", "再写", "重新生成", "重新打包", "重新规划", "重新出", "微调")
_EDIT_VERBS = (
    "改写", "美化", "润色", "排版", "重写", "补充", "纠正", "替换", "更新", "修改",
    "改一下", "改成", "写成", "帮我改", "请改", "改掉",
)
_FIELD_TOKENS: tuple[tuple[MaterialField, tuple[str, ...]], ...] = (
    ("statement", ("题面", "题目描述", "题意")),
    ("input_description", ("输入说明", "输入描述", "输入格式")),
    ("output_description", ("输出说明", "输出描述", "输出格式")),
)
_STANDARD = ("标程", "标准程序", "参考程序", "standard")
_PLAN_DRAFT = ("方案", "覆盖", "测例", "边界", "压力", "随机", "组数", "比较方式", "草案", "对照")
_STATUS = (
    "到哪了", "到哪一步", "现在怎样", "现在怎么样", "进度", "缺什么", "还差什么",
    "卡在哪", "下一步做什么", "现在做什么", "还要做什么", "完成了吗", "好了吗",
)
_LIST_PACKS = (
    "有哪些数据包", "有几版数据包", "有几个数据包", "列出数据包", "所有数据包",
    "全部数据包", "数据包版本", "数据包有哪些", "有几版 zip", "有几版zip",
    "有几个 zip", "有几个zip", "列出 zip", "列出zip", "所有 zip", "所有zip",
    "全部 zip", "全部zip", "data.zip 版本", "data.zip版本", "历史版本列表",
    "本会话的数据包", "本会话数据包", "各版数据包", "各个数据包",
)
_DOWNLOAD = (
    "下载数据包", "下载 data.zip", "下载data.zip", "下载 zip", "下载zip",
    "历史 zip", "历史zip", "历史数据包", "数据包在哪", "zip 在哪", "zip在哪",
    "给我数据包", "给我 zip", "给我zip", "取回数据包",
)
_EXPORT_MD = (
    "导出题面", "导出 markdown", "导出markdown", "导出 md", "导出md",
    "下载题面", "下载 markdown", "下载markdown", "下载 md", "下载md",
    "题面 markdown", "题面markdown", "题面 md", "题面md",
    "导出题目", "导出 statement", "statement.md", "生成 markdown", "生成markdown",
)
_ERROR = (
    "为什么失败", "失败原因", "报错", "什么错", "怎么修", "看日志", "失败日志",
    "打包失败", "生成失败", "出错了", "哪里错了",
)
_CLARIFY = (
    "几个选项", "有哪些方案", "给我选项", "列几个", "怎么选", "帮我选",
    "有什么选择", "给几个方向",
)


@dataclass(frozen=True)
class IntentResult:
    name: IntentName
    confidence: float
    target_stage: Continuation | None = None
    fields: tuple[MaterialField, ...] = ()
    reason: str = ""
    rewrite: bool = False

    def as_prompt_dict(self) -> dict:
        data = {
            "name": self.name,
            "confidence": round(self.confidence, 3),
            "reason": self.reason,
        }
        if self.target_stage is not None:
            data["target_stage"] = self.target_stage
        if self.fields:
            data["fields"] = list(self.fields)
        if self.rewrite:
            data["rewrite"] = True
        return data


def wants_rewrite(question: str) -> bool:
    return any(word in (question or "") for word in _REWRITE)


def continuation_intent(question: str) -> Continuation | None:
    """Same contract as the former stage_dossier.detect_intent."""
    text = " ".join((question or "").split())
    if not text:
        return None
    folded = text.casefold()
    if any(phrase in text for phrase in _HOLD_CONTINUE):
        return None
    asking = any(word in text for word in _ASKING) or text.endswith(("吗", "?", "？"))
    rewrite = wants_rewrite(text)
    cont = any(word in text for word in _CONTINUE)
    write = any(word in text for word in _WRITE)
    mentioned = _mentioned(folded)
    if asking and not (cont or rewrite or write):
        return None
    if not mentioned:
        if _bare(text) or (cont and not write):
            return "next"
        if any(word in text for word in _START):
            return "plan"
        return None
    if cont or rewrite or write or "写" in text or any(word in text for word in _START):
        return mentioned[-1]
    return None


def classify_ask_intent(question: str, stage: dict | None = None) -> IntentResult:
    """Richer labels for Ask prompt hints; the gate still uses continuation_intent."""
    text = " ".join((question or "").split())
    if not text:
        return IntentResult("unknown", 0.0, reason="empty")

    fields = _edit_fields(text)
    if fields and _edit_requested(text):
        return IntentResult(
            "edit_materials",
            0.9,
            fields=fields,
            reason="user asked to rewrite material fields",
        )

    if _standard_edit_requested(text):
        return IntentResult(
            "edit_standard",
            0.88,
            reason="user asked to write or change the standard program",
        )

    if _looks_status(text):
        open_stage = _open_stage(stage)
        return IntentResult(
            "status",
            0.9,
            target_stage=open_stage,
            reason="user asked for progress or missing work",
        )

    if _looks_error(text):
        return IntentResult(
            "explain_error",
            0.88,
            reason="user asked to explain a failure or log",
        )

    if _looks_list_packs(text):
        return IntentResult(
            "list_packs",
            0.92,
            target_stage="pack",
            reason="user asked to list conversation data.zip versions",
        )

    if _looks_export_markdown(text):
        return IntentResult(
            "export_markdown",
            0.93,
            reason="user asked to export problem statement as markdown file",
        )

    if _looks_download(text):
        return IntentResult(
            "download_pack",
            0.9,
            target_stage="pack",
            reason="user asked where to get or download data.zip",
        )

    if _looks_clarify(text):
        return IntentResult(
            "clarify",
            0.85,
            reason="user asked for options or directions",
        )

    cont = continuation_intent(text)
    rewrite = wants_rewrite(text)
    asking = any(word in text for word in _ASKING) or text.endswith(("吗", "?", "？"))

    if cont is None:
        if asking:
            return IntentResult("qa", 0.85, reason="question without continuation")
        if any(word in text for word in _PLAN_DRAFT):
            return IntentResult("plan_draft", 0.55, reason="plan vocabulary without start")
        return IntentResult("unknown", 0.4, reason="no strong cue")

    if cont == "next":
        return IntentResult(
            "resume_stage",
            0.95 if _bare(text) else 0.85,
            target_stage=_open_stage(stage) or "next",
            reason="bare or generic continue",
        )

    if cont == "plan":
        if any(word in text for word in _START):
            return IntentResult("start_plan", 0.9, target_stage="plan", rewrite=rewrite,
                                reason="explicit start verbs")
        return IntentResult("resume_stage", 0.9, target_stage="plan", rewrite=rewrite,
                            reason="plan-stage continuation")

    return IntentResult(
        "resume_stage",
        0.9,
        target_stage=cont,
        rewrite=rewrite,
        reason="stage mentioned with continuation",
    )


def _edit_requested(text: str) -> bool:
    if any(verb in text for verb in _EDIT_VERBS):
        return True
    return any(
        token in text and any(cue in text for cue in ("写成", "改成", "替换", "如下", "下面"))
        for _, tokens in _FIELD_TOKENS
        for token in tokens
    )


def _standard_edit_requested(text: str) -> bool:
    has_standard = (
        "标程" in text or "标准程序" in text or "参考程序" in text
        or "standard" in text.casefold()
    )
    if not has_standard:
        return False
    return any(verb in text for verb in _EDIT_VERBS) or any(
        cue in text for cue in (
            "写标程", "补标程", "标程写成", "标程改成", "帮我写标程", "写一下标程",
            "写参考程序", "写标准程序",
        )
    )


def _looks_status(text: str) -> bool:
    if any(phrase in text for phrase in _STATUS):
        return True
    if text.endswith(("吗", "?", "？")) and any(
            word in text for word in ("进度", "缺", "完成", "好了", "到哪")):
        return True
    return False


def _looks_error(text: str) -> bool:
    return any(phrase in text for phrase in _ERROR)


def _looks_list_packs(text: str) -> bool:
    if any(phrase in text for phrase in _LIST_PACKS):
        return True
    listing = any(word in text for word in ("有哪些", "有几版", "有几个", "列出", "全部", "所有", "各版", "各个"))
    packish = any(token in text.casefold() for token in ("data.zip", "zip", "数据包"))
    return listing and packish and "方案" not in text


def _looks_download(text: str) -> bool:
    if any(phrase in text for phrase in _DOWNLOAD):
        return True
    has_download = "下载" in text or "取回" in text
    has_pack = any(token in text.casefold() for token in ("data.zip", "zip", "数据包"))
    return has_download and has_pack


def _looks_export_markdown(text: str) -> bool:
    if any(phrase in text for phrase in _EXPORT_MD):
        return True
    lowered = text.casefold()
    wants_file = any(word in text for word in ("导出", "下载", "生成")) or "export" in lowered
    mdish = any(token in lowered for token in ("markdown", ".md", " md", "题面md", "题面 md"))
    statementish = any(word in text for word in ("题面", "题目", "statement")) or "markdown" in lowered
    # Avoid stealing data.zip download intent.
    if any(token in lowered for token in ("data.zip", "zip", "数据包")):
        return False
    return wants_file and mdish and statementish


def _looks_clarify(text: str) -> bool:
    return any(phrase in text for phrase in _CLARIFY)


def _edit_fields(text: str) -> tuple[MaterialField, ...]:
    found: list[MaterialField] = []
    for field, tokens in _FIELD_TOKENS:
        if any(token in text for token in tokens):
            found.append(field)
    if "输入" in text and "input_description" not in found and any(
            word in text for word in ("说明", "描述", "格式", "约束")):
        found.append("input_description")
    if "输出" in text and "output_description" not in found and any(
            word in text for word in ("说明", "描述", "格式", "约定")):
        found.append("output_description")
    seen: set[str] = set()
    ordered: list[MaterialField] = []
    for field in found:
        if field not in seen:
            seen.add(field)
            ordered.append(field)
    return tuple(ordered)


def _open_stage(stage: dict | None) -> Continuation | None:
    if not isinstance(stage, dict):
        return None
    open_stage = stage.get("open")
    if open_stage in {"plan", "generator", "validator", "pack"}:
        return open_stage  # type: ignore[return-value]
    return None


def _bare(text: str) -> bool:
    folded = re.sub(r"[\s，,。！？!?.、]", "", text)
    return folded in _BARE_CONTINUE


def _mentioned(folded: str) -> list[Continuation]:
    words = (
        ("pack", ("data.zip", "数据包", "打包")),
        ("validator", ("校验器", "validator")),
        ("generator", ("生成器", "generator")),
        ("plan", ("数据方案", "规划", "方案", "range")),
    )
    found = []
    for stage, tokens in words:
        positions = [folded.find(token) for token in tokens if folded.find(token) >= 0]
        if positions:
            found.append((min(positions), stage))
    found.sort()
    return [stage for _, stage in found]  # type: ignore[misc]
