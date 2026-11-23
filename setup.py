#!/usr/bin/env python3
"""兼容交互初始化入口；pip/setuptools 构建时只读取 pyproject.toml 元数据。"""
import sys


if __name__ == "__main__":
    # setuptools 的 PEP 517/660 后端用 exec 执行 setup.py，并将标准构建命令置于 argv。
    # 这些命令绝不能进入交互式 API Key 配置流程。
    build_commands = {
        "egg_info", "dist_info", "editable_wheel", "bdist_wheel", "sdist",
        "build", "build_py", "build_ext", "install", "develop", "clean", "check",
    }
    if any(arg in build_commands for arg in sys.argv[1:]):
        from setuptools import setup
        setup()
    else:
        from scripts.bootstrap_env import main
        try:
            main()
        except KeyboardInterrupt:
            print("\n已取消。")
            raise SystemExit(130) from None
