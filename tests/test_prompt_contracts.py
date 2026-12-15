"""阶段提示词契约隔离；不调用模型。"""
import pytest

from agent import prompts
from agent.prompts import builders
from agent.prompts.core import MATERIALS_SCOPE, WRITE_CONTENT_GATE, SOURCE_PRIORITY


@pytest.mark.parametrize("build", [
    prompts.build_full_prompt, prompts.build_range_prompt, prompts.build_planner_prompt,
    prompts.build_coder_prompt, prompts.build_coder_rewrite_prompt, prompts.build_gen_fixer_prompt,
    prompts.build_special_coder_prompt, prompts.build_special_fixer_prompt,
    prompts.build_checker_planner_prompt, prompts.build_checker_coder_prompt,
    prompts.build_reviewer_prompt, prompts.build_fixer_prompt,
])
def test_material_cannot_override_current_stage(build):
    assert build().count(MATERIALS_SCOPE) == 1


def test_range_entry_points_stop_on_valid_write_and_keep_zero_answer_legal():
    from server.range_agent import RANGE_ONLY_PROMPT

    for text in (prompts.build_range_prompt(), RANGE_ONLY_PROMPT):
        assert "成功后系统自动结束" in text
        assert "答案可以为零" in text
        assert "写完并确认合法后调用" not in text
        assert "完成任务必须调 finish" not in text
    assert "复用" in prompts.build_range_prompt()


def test_keyword_hints_require_an_input_guarantee():
    from knowledge.struct_hints import scan_structural_hints

    count_task = scan_structural_hints("给定一个图，求哈密顿路径数量。")
    assert "允许的反例" in count_task and "不存在路径的图" in count_task
    assert "唯一汇点" not in count_task
    assert "BFS 染色" in scan_structural_hints("输入保证是二分图。")
    assert not scan_structural_hints("输出两个整数的和。")


def test_truncated_standard_source_does_not_advertise_execution_to_planner():
    from runners.prompts import build_std_block

    excerpt = build_std_block("A" * 7000 + "B" * 7000, "cpp")
    assert "中间部分已省略" in excerpt and "run_std" not in excerpt
    assert "A" * 6000 in excerpt and "B" * 4000 in excerpt


def test_planner_accounts_for_slots_reserved_by_batch_scheduler():
    from pipeline.gen_data import pick_type
    from runners.agent import _build_planner_task, _build_coder_task

    edges = ["edge_n1", "edge_nmax", "chain", "star"]
    slots = [pick_type(i, 28, edges, scheme_schedule=[("path", 1)]) for i in range(28)]
    assert slots[:4] == edges and slots[-1] == "special:path"
    assert slots.count("random") == 23
    spec = {"count": 28, "edge_cases": edges, "special_schemes": [{"id": "path", "samples_per_scheme": 1}]}
    _, planner_task = _build_planner_task("", "", "", "", spec, "graph")
    coder_task = _build_coder_task("", "", "", "", spec, "graph", "")
    for task in (planner_task, coder_task):
        assert "random 23 组，--index 为 4 至 26" in task
    plan = prompts.build_planner_prompt()
    assert "按实际 random 编号" in plan
    assert "声明套件内 3^k 组合都要出现" not in plan


@pytest.mark.parametrize("build", [
    prompts.build_coder_prompt, prompts.build_coder_rewrite_prompt,
    prompts.build_gen_fixer_prompt, prompts.build_special_coder_prompt,
    prompts.build_special_fixer_prompt, prompts.build_checker_coder_prompt,
])
def test_delivery_contract_once_per_stage(build):
    text = build()
    assert text.count(WRITE_CONTENT_GATE) == 1


def test_delivery_contract_has_no_regular_generator_policy():
    for policy in ("gen_plan.md", "edge_cases", "random", "首轮只 write_gen"):
        assert policy not in WRITE_CONTENT_GATE


@pytest.mark.parametrize("problem_type", [None, "graph", "string", "tree"])
@pytest.mark.parametrize("build", [prompts.build_special_coder_prompt, prompts.build_special_fixer_prompt])
def test_special_contract_does_not_import_regular_generator_handbook(build, problem_type):
    text = build(problem_type)
    assert "gen.cpp 必须满足" not in text
    assert "gen_plan" not in text
    assert "每个 edge_cases 名都必须有 --type 分支" not in text
    assert "special:<scheme_id>" in text
    assert "check_special.cpp" in text
    assert "stdin" in text
    assert "decimals=k" in text
    assert "超 64 位" in text
    assert 'opt<int>("type")' in text  # 禁用整数 type 的提醒仍保留
    assert "range 对应默认值" in text
    assert "rnd.next 合法签名" in text


def test_regular_coder_retains_coverage_and_single_write_order():
    text = prompts.build_coder_prompt()
    assert "每个 edge_cases 名都必须有 --type 分支" in text
    assert text.count("【写入顺序 · 防截断】") == 1
    assert "首轮只 write_gen" in text
    assert text.count(SOURCE_PRIORITY) == 1
    assert "> range.json > 题面/标程" not in text


@pytest.mark.parametrize("constraint,expected", [
    ({"type": "int", "min": 1, "max": 200000}, True),
    ({"type": "long", "min": 1, "max": 100}, False),
    ([1, 200000], True), ([1, "large"], False),
    ({"type": "string", "max": "large"}, False),
    ({"max": None}, False),
])
def test_perf_selection_supports_typed_constraints(constraint, expected):
    assert builders._needs_perf("array", {"constraints": {"n": constraint}}) is expected
