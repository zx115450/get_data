#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键初始化：交互填写大模型配置 → 生成 .env → 创建 venv → 安装依赖。

用法（在项目根目录）：
    python setup.py
    # 或：python scripts/bootstrap_env.py

Windows 可在项目目录打开终端执行上述命令。

完成后用 PyCharm 打开本项目，解释器选 .venv，用 CLI（python main.py …）或按 README 启动 Web 工作台。

说明：交互实现集中在本文件；setup.py 是兼容入口与 setuptools 构建桥接。
包元数据以 pyproject.toml 为准。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from urllib.parse import urlsplit
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# 若从 scripts/bootstrap_env.py 运行，ROOT 为仓库根
if ROOT.name == "scripts":
    ROOT = ROOT.parent
ENV_PATH = ROOT / ".env"
VENV_DIR = ROOT / ".venv"

# 预设：显示名 -> (base_url, 默认模型)
CHAT_PRESETS: dict[str, tuple[str, str]] = {
    "1": ("https://api.deepseek.com/v1", "deepseek-chat"),
    "2": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-turbo"),
    "3": ("https://open.bigmodel.cn/api/paas/v4", "glm-4-flash"),
    "4": ("", "gpt-4o-mini"),  # OpenAI 官方，base 可留空
    "5": ("", ""),  # 自定义
}

CHAT_LABELS = {
    "1": "DeepSeek（推荐国内）",
    "2": "通义千问 / 阿里云 DashScope",
    "3": "智谱 GLM",
    "4": "OpenAI 官方",
    "5": "自定义（自己填 Base URL 和模型名）",
}

EMBED_PRESETS: dict[str, tuple[str, str]] = {
    "1": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "text-embedding-v3"),
    "2": ("https://open.bigmodel.cn/api/paas/v4", "embedding-3"),
    "3": ("", "text-embedding-3-small"),
    "4": ("", ""),
}

EMBED_LABELS = {
    "1": "通义千问 embedding（推荐国内，配合 DeepSeek 聊天）",
    "2": "智谱 embedding-3",
    "3": "OpenAI text-embedding-3-small",
    "4": "自定义",
}


def _print(msg: str = "") -> None:
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("gbk", errors="replace").decode("gbk"))


def _input(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        raw = ""
    return raw if raw else default


def _yes_no(prompt: str, default: bool = False) -> bool:
    d = "Y/n" if default else "y/N"
    while True:
        ans = _input(f"{prompt} ({d})", "y" if default else "n").lower()
        if ans in ("y", "yes", "是"):
            return True
        if ans in ("n", "no", "否"):
            return False
        if not ans:
            return default
        _print("请输入 y 或 n")


def _choose(title: str, labels: dict[str, str]) -> str:
    _print(f"\n{title}")
    for k, name in labels.items():
        _print(f"  {k}. {name}")
    keys = set(labels)
    while True:
        choice = _input("请输入序号", "1")
        if choice in keys:
            return choice
        _print(f"无效序号，请输入 {'/'.join(sorted(keys))}")


def _escape_env(value: str) -> str:
    """简单转义：含空格或 # 时加引号。"""
    if not value:
        return ""
    if any(c in value for c in ' \t#"\'\\'):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def collect_chat_config() -> tuple[str, str, str]:
    choice = _choose("选择【聊天大模型】供应商（写 gen/validator 用）", CHAT_LABELS)
    base, model = CHAT_PRESETS[choice]
    if choice == "5":
        base = _input("LLM Base URL（OpenAI 兼容，如 https://api.xxx.com/v1）")
        model = _input("模型名称", "gpt-4o-mini")
    else:
        model = _input("模型名称（回车用默认）", model)
        if choice == "4" and not base:
            custom_base = _input("Base URL（OpenAI 官方可直接回车留空）", "")
            base = custom_base

    api_key = ""
    while not api_key:
        api_key = _input("聊天模型 API Key")
        if not api_key:
            _print("API Key 不能为空")
    return api_key, base, model


def collect_embed_config() -> tuple[str, str, str] | None:
    if not _yes_no("是否启用 Embedding / RAG 语义召回？", default=False):
        _print("已跳过 Embedding：将按题型关键词选用固定模板。")
        return None

    choice = _choose("选择【Embedding】供应商", EMBED_LABELS)
    base, model = EMBED_PRESETS[choice]
    if choice == "4":
        base = _input("Embedding Base URL")
        model = _input("Embedding 模型名", "text-embedding-v3")
    else:
        model = _input("Embedding 模型名（回车用默认）", model)
        if choice == "3":
            custom_base = _input("Base URL（OpenAI 官方可回车留空）", "")
            base = custom_base

    api_key = ""
    while not api_key:
        api_key = _input("Embedding API Key")
        if not api_key:
            _print("API Key 不能为空")
    return api_key, base, model


def write_env(
    chat_key: str,
    chat_base: str,
    chat_model: str,
    embed: tuple[str, str, str] | None,
) -> None:
    if ENV_PATH.exists():
        if not _yes_no(f"已存在 {ENV_PATH.name}，是否覆盖？", default=False):
            _print("保留原有 .env，不覆盖。")
            return

    lines = [
        "# 由初始化脚本自动生成，勿提交到 Git",
        "",
        "# ---- 聊天模型 ----",
        f"LLM_API_KEY={_escape_env(chat_key)}",
        f"LLM_BASE_URL={_escape_env(chat_base)}",
        f"LLM_MODEL={_escape_env(chat_model)}",
        "",
        "# ---- Embedding / RAG（留空则自动降级为关键词模板）----",
    ]
    if embed:
        ek, eb, em = embed
        lines.extend([
            f"EMBEDDING_API_KEY={_escape_env(ek)}",
            f"EMBEDDING_BASE_URL={_escape_env(eb)}",
            f"LLM_EMBEDDING_MODEL={_escape_env(em)}",
        ])
    else:
        lines.extend([
            "EMBEDDING_API_KEY=",
            "EMBEDDING_BASE_URL=",
            "LLM_EMBEDDING_MODEL=",
        ])

    lines.extend([
        "",
        "# ---- 服务器 ----",
        "SERVER_HOST=127.0.0.1",
        "SERVER_PORT=8000",
        "",
    ])
    ENV_PATH.write_text("\n".join(lines), encoding="utf-8")
    _print(f"已写入 {ENV_PATH}")


def _venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


# 单次只用一个索引，不混用 extra-index-url，避免不同源之间的包选择歧义。
PIP_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
PYPI_INDEX_URL = "https://pypi.org/simple"


def _source_label(url: str) -> str:
    """日志不回显自定义索引里可能携带的账号、口令或 query token。"""
    return urlsplit(url).hostname or "自定义源"


def _pip(vpy: Path, *args: str, index_url: str = PIP_INDEX_URL,
         fallback: bool = True, timeout: int = 30, retries: int = 2) -> None:
    """显式解释器、可见进度、有限重试；受控地从默认镜像回退官方源。"""
    sources = [index_url]
    if fallback and index_url.rstrip("/") == PIP_INDEX_URL.rstrip("/"):
        sources.append(PYPI_INDEX_URL)
    for position, source in enumerate(sources):
        command = [
            str(vpy), "-m", "pip", "--disable-pip-version-check",
            *args, "--timeout", str(timeout), "--retries", str(retries),
            "--index-url", source,
        ]
        _print(f"  下载源: {_source_label(source)}")
        # 显式源不被系统 extra-index/no-index/find-links 偷偷混入；保留环境变量中的代理/CA。
        env = dict(os.environ)
        for name in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_NO_INDEX", "PIP_FIND_LINKS"):
            env.pop(name, None)
        env["PIP_CONFIG_FILE"] = os.devnull
        env["PIP_NO_INPUT"] = "1"
        completed = subprocess.run(command, cwd=ROOT, env=env, check=False)
        if completed.returncode == 0:
            return
        if position + 1 == len(sources):
            # 不在异常里泄露可能含密码的完整命令。
            raise RuntimeError(f"pip 安装失败（退出码 {completed.returncode}，源 {_source_label(source)}）")
        _print("  镜像安装失败，使用官方 PyPI 重试；已下载的缓存会继续复用。")


def ensure_venv_and_deps(*, index_url: str = PIP_INDEX_URL, fallback: bool = True,
                         dev: bool = True, upgrade: bool = False,
                         timeout: int = 30, retries: int = 2) -> None:
    if sys.version_info < (3, 10):
        raise RuntimeError("需要 Python 3.10+，请先安装受支持的 Python。")
    if not (ROOT / "pyproject.toml").is_file():
        raise RuntimeError("缺少 pyproject.toml，请使用完整项目目录。")
    vpy = _venv_python()
    if not VENV_DIR.exists():
        _print(f"\n[1/4] 创建虚拟环境: {VENV_DIR}")
        subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], cwd=ROOT, check=True)
    else:
        _print(f"\n[1/4] 复用虚拟环境: {VENV_DIR}")
    if not vpy.is_file():
        raise RuntimeError(f"虚拟环境不完整，找不到 {vpy}；请检查或手动重命名旧 .venv 后重试。")
    # 旧环境可能绑定了已卸载的解释器，不能仅检查 python.exe 存在。
    subprocess.run([str(vpy), "-c", "import sys; assert sys.version_info >= (3,10), 'Python 3.10+ required'"],
                   cwd=ROOT, check=True)
    pip_check = subprocess.run([str(vpy), "-m", "pip", "--version"], cwd=ROOT, check=False)
    if pip_check.returncode:
        _print("  修复虚拟环境中的 pip…")
        subprocess.run([str(vpy), "-m", "ensurepip", "--upgrade"], cwd=ROOT, check=True)

    options = dict(index_url=index_url, fallback=fallback, timeout=timeout, retries=retries)
    _print("[2/4] 准备构建工具（已满足版本时复用，不强制升级）…")
    upgrade_args = ["--upgrade"] if upgrade else []
    _pip(vpy, "install", *upgrade_args, "pip>=23", "setuptools>=64", "wheel", **options)
    _print("[3/4] 安装项目与依赖（一次解析，优先 wheel，保留下载缓存）…")
    project = str(ROOT) + ("[dev]" if dev else "")
    _pip(vpy, "install", *upgrade_args, "--prefer-binary", "--no-build-isolation", "-e", project, **options)
    _print("[4/4] 检查依赖兼容性…")
    subprocess.run([str(vpy), "-m", "pip", "check"], cwd=ROOT, check=True)
    _print("依赖安装与检查完成。")


def print_pycharm_tips() -> None:
    vpy = _venv_python()
    _print("\n" + "=" * 56)
    _print("初始化完成。下一步：")
    _print("  1. File → Open → 选择本项目文件夹")
    _print("  2. Settings → Project → Python Interpreter")
    _print(f"     选择已有解释器: {vpy}")
    _print("  3. CLI 造数：python main.py check-config")
    _print("     或按 README 启动 Web 工作台（需 PostgreSQL 等）")
    _print("")
    _print("命令行示例：")
    if os.name == "nt":
        _print("  .\\.venv\\Scripts\\activate")
        _print("  python main.py check-config")
    else:
        _print("  source .venv/bin/activate")
        _print("  python main.py check-config")
    _print("=" * 56)
    _print("提醒：出 C++ 数据需要本机已安装 g++，并在 PATH 中。")


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return number


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="初始化配置与虚拟环境；--deps-only 可单独安装依赖")
    parser.add_argument("--deps-only", action="store_true", help="仅安装依赖，不询问 API Key、不修改 .env")
    parser.add_argument("--runtime-only", action="store_true", help="不安装 pytest 等开发依赖")
    parser.add_argument("--upgrade", action="store_true", help="主动升级已安装的工具与直接依赖")
    parser.add_argument("--index-url", default=os.environ.get("PIP_INDEX_URL") or PIP_INDEX_URL,
                        help="指定 pip 索引；也可通过 PIP_INDEX_URL 设置")
    parser.add_argument("--no-fallback", action="store_true", help="禁用默认镜像失败后的官方源回退")
    parser.add_argument("--timeout", type=_positive_int, default=30, help="单次网络超时秒数（默认 30）")
    parser.add_argument("--retries", type=_positive_int, default=2, help="网络重试次数（默认 2）")
    args = parser.parse_args(argv)
    if urlsplit(args.index_url).scheme not in {"https", "http"} or not urlsplit(args.index_url).hostname:
        parser.error("--index-url 必须是有效的 HTTP(S) 索引地址")
    _print("ACM 出数据工具 — 环境初始化")
    _print(f"项目目录: {ROOT}")
    if not args.deps_only:
        if not ENV_PATH.is_file() or _yes_no("已有 .env，是否重新配置模型？", default=False):
            chat_key, chat_base, chat_model = collect_chat_config()
            embed = collect_embed_config()
            write_env(chat_key, chat_base, chat_model, embed)
        else:
            _print("保留已有 .env。")
    install = args.deps_only or _yes_no("是否现在创建虚拟环境并安装依赖？", default=True)
    if install:
        try:
            ensure_venv_and_deps(
                index_url=args.index_url, fallback=not args.no_fallback,
                dev=not args.runtime_only, upgrade=args.upgrade,
                timeout=args.timeout, retries=args.retries,
            )
        except (subprocess.CalledProcessError, OSError, RuntimeError) as exc:
            _print(f"安装未完成：{exc}")
            _print("检查网络、代理与 Python 版本后，可重新运行 python setup.py --deps-only。")
            raise SystemExit(1) from None
        print_pycharm_tips()
    else:
        _print("已跳过依赖安装；稍后可执行 python setup.py --deps-only。")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        _print("\n已取消。")
        sys.exit(130)
