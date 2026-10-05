"""开发目录与 PyInstaller 安装目录的路径。

开发时读写都在仓库根。打包后：
- 只读资源（sandbox、data、.env.example）在 _internal（sys._MEIPASS）
- 可写数据（.env、problems、jobs、.cache）在 exe 所在安装目录
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def dev_root() -> Path:
    return Path(__file__).resolve().parent.parent


def bundle_root() -> Path:
    """只读资源根。"""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return dev_root()


def user_root() -> Path:
    """可写数据根。打包后与安装目录相同，便于找到 .env 和题目。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return dev_root()


def env_file() -> Path:
    return user_root() / ".env"


def server_launch_command(host: str, port: int) -> list[str]:
    """GUI 拉起后端的命令。打包后复用同一个 exe 的 --server。"""
    if is_frozen():
        return [
            sys.executable,
            "--server",
            "--host",
            host,
            "--port",
            str(port),
        ]
    return [
        sys.executable,
        "-m",
        "uvicorn",
        "server.app:app",
        "--host",
        host,
        "--port",
        str(port),
        "--no-access-log",
        "--log-level",
        "warning",
    ]


def prepare_runtime() -> None:
    """保证 .env 存在并载入。不覆盖用户已经填过的配置。"""
    root = user_root()
    root.mkdir(parents=True, exist_ok=True)
    (root / "problems").mkdir(exist_ok=True)
    (root / "jobs").mkdir(exist_ok=True)
    (root / ".cache").mkdir(exist_ok=True)

    target = root / ".env"
    if not target.is_file():
        example = bundle_root() / ".env.example"
        if example.is_file():
            shutil.copyfile(example, target)
        else:
            target.write_text("LLM_API_KEY=\nLLM_MODEL=gpt-4o-mini\n", encoding="utf-8")
    load_dotenv(target, override=False)
