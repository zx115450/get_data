from pathlib import Path

from pipeline.contest_flow import case_steps


def test_a_case_runs_generator_then_validator_then_solution():
    steps = case_steps(
        generator=["gen"], validator=["val"], solution=["std"], checker=None,
        flags=["--seed", "0"], input_path=Path("case.in"), output_path=Path("case.out"),
        answer_path=Path("case.ans"),
    )
    assert [step.phase for step in steps] == ["generator", "validator", "solution"]
    assert steps[0].command == ["gen", "--seed", "0"]
    assert steps[0].stdout == Path("case.in")
    assert steps[1].stdin == Path("case.in") and steps[1].stdout is None


def test_special_judge_reads_input_output_and_jury_answer():
    steps = case_steps(
        generator=["gen"], validator=["val"], solution=["std"], checker=["checker"],
        flags=[], input_path=Path("case.in"), output_path=Path("case.out"),
        answer_path=Path("case.ans"),
    )
    checker = steps[-1]
    assert checker.phase == "checker"
    assert checker.command == ["checker", "case.in", "case.out", "case.ans"]
    assert checker.stdin is None
