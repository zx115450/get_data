"""打包后的后端入口：由 ACM出数据.exe --server 启动，不再调用系统 Python。"""
from __future__ import annotations

import argparse

import uvicorn

from server.app import app


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--server", action="store_true")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args, _unknown = parser.parse_known_args()

    from config.settings import get_settings

    settings = get_settings()
    host = args.host or settings.server_host
    port = args.port or settings.server_port
    uvicorn.run(
        app,
        host=host,
        port=int(port),
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
