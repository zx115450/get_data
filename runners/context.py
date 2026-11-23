"""阶段间传递的材料；只有渲染消息时才拼接标签，不从提示词反向解析业务字段。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GenerationContext:
    statement: str
    range_description: str
    output_description: str
    std_source: str
    std_for_prompt: str
    lang: str
    original_statement: str = ""
    original_range: str = ""
    user_requirements: str = ""
    special_note: str = ""
    structural_hints: str = ""
    resume_failure: str = ""

    def render_fallback_task(self) -> str:
        """无计划时使用完整材料；答案输出描述不属于生成器 stdout 规格。"""
        from runners.prompts import build_std_block

        parts = [
            "请为下面的算法题生成测试数据。",
            f"【题面】（已自动简化为纯文本）\n{self.statement}",
            f"【数据范围描述】\n{self.range_description}",
        ]
        if self.output_description.strip():
            parts.append(
                f"【输出描述 · 标程答案，不是 gen 输出】\n{self.output_description}\n"
                "gen 的 stdout 必须是题目输入；此描述仅供理解答案语义与标程复杂度。"
            )
        if self.original_statement.strip() or self.original_range.strip():
            parts.append(
                "【原始题面 / 范围描述（未简化，供参考）】\n"
                f"{self.original_statement}\n\n{self.original_range}\n"
                "以上原始文本可能与简化版有差异，若冲突请优先以原始文本为准。"
            )
        parts.append(build_std_block(self.std_for_prompt, self.lang))
        parts.append(
            "【range 流程】Range Agent 审核/新建方案，最终以审核后的 range.json 编写 gen/validator。"
        )
        if self.user_requirements.strip():
            parts.append(
                f"【用户提示词 · 造数据注意事项】\n{self.user_requirements}\n"
                "以上为用户对数据生成的额外要求，写 gen.cpp / validator.cpp 与 range.json 时请务必遵守。"
            )
        parts.extend([self.special_note, self.structural_hints, self.resume_failure])
        return "\n\n".join(part for part in parts if part)
