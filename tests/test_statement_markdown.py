"""OJ-style statement Markdown export."""
from server.web.statement_markdown import (
    build_problem_markdown, parse_embedded_statement, safe_filename,
)


def test_build_exports_luogu_style_sections():
    md = build_problem_markdown(
        title="A+B Problem",
        materials={
            "statement": "给定两个整数 $a, b$ ，求它们的和。\n\n## 样例 #1\n### 样例输入\n1 2\n### 样例输出\n3\n\n## 提示\n注意溢出。",
            "input_description": "一行两个整数 $a, b$。",
            "output_description": "一行一个整数。",
        },
    )
    assert md.startswith("# A+B Problem\n")
    assert "## 题目描述" in md
    assert "给定两个整数" in md
    assert "## 输入格式" in md
    assert "## 输出格式" in md
    assert "## 样例 #1" in md
    assert "### 样例输入" in md and "1 2" in md
    assert "### 样例输出" in md and "3" in md
    assert "## 提示" in md and "注意溢出" in md
    # Samples/hints should be peeled out of 描述 body.
    body = md.split("## 输入格式")[0]
    assert "样例 #1" not in body
    assert "注意溢出" not in body


def test_hydro_fences_become_sample_pairs():
    parsed = parse_embedded_statement(
        "求 a+b。\n\n```input1\n1 2\n```\n```output1\n3\n```\n"
    )
    assert parsed.body == "求 a+b。"
    assert len(parsed.samples) == 1
    assert parsed.samples[0].input_text == "1 2"
    assert parsed.samples[0].output_text == "3"
    md = build_problem_markdown(
        title="Sum",
        materials={"statement": "求 a+b。\n```input1\n1 2\n```\n```output1\n3\n```",
                   "input_description": "", "output_description": ""},
    )
    assert "## 样例 #1" in md


def test_safe_filename_strips_path_chars():
    assert safe_filename("A+B Problem") == "A+B Problem.md"
    assert "/" not in safe_filename("a/b:c")
    assert safe_filename("  ") == "problem.md"
