"""兼容入口：python gui.py。打包后的 exe 也从这里启动。"""
from __future__ import annotations

import multiprocessing
import sys


def main() -> None:
    multiprocessing.freeze_support()
    from utils.runtime_paths import prepare_runtime

    prepare_runtime()
    if "--server" in sys.argv:
        from server.frozen_runner import main as server_main

        server_main()
        return
    from gui.app import main as gui_main

    gui_main()


if __name__ == "__main__":
    main()
