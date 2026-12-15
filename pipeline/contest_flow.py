"""One generated case follows the testlib roles, in the tcframe order.

generator writes a single input to stdout.
validator reads that input and checks constraints, not cosmetic spacing.
solution reads the input and writes the jury answer.
checker, only for a special judge, reads the input, the answer being judged,
and the jury answer. It accepts or rejects the answer itself. Spaces and line
breaks are not part of that decision.

Interactive problems are a different loop and are not represented here.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CaseStep:
    phase: str
    title: str
    command: list[str]
    stdin: Path | None
    stdout: Path | None


def case_steps(*, generator: list[str], validator: list[str], solution: list[str],
               checker: list[str] | None, flags: list[str], input_path: Path, output_path: Path,
               answer_path: Path) -> list[CaseStep]:
    steps = [
        CaseStep("generator", "生成器", [*generator, *flags], None, input_path),
        CaseStep("validator", "校验器", validator, input_path, None),
        CaseStep("solution", "标程", solution, input_path, output_path),
    ]
    if checker is not None:
        # testlib: argv is input, contestant output, jury answer.
        steps.append(CaseStep(
            "checker", "特殊判题",
            [*checker, str(input_path), str(output_path), str(answer_path)],
            None, None,
        ))
    return steps
