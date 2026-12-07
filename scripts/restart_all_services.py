#!/usr/bin/env python3
r"""TestLab 全服务重启的兼容入口。

    .venv\Scripts\python.exe scripts\restart_all_services.py
    .venv\Scripts\python.exe scripts\restart_all_services.py status

服务定义、PID/日志、依赖安装、生产构建、MCP、LangGraph 和 worker 均由
scripts/testlab_stack.py 统一维护。旧入口不再维护第二套停止或端口占用逻辑。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.testlab_stack import main as stack_main


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    if arguments and arguments[0] == "--child":
        # Accepted only for compatibility with historical detached relaunches.
        arguments = arguments[1:]
    if not arguments:
        arguments = ["restart"]
    if arguments[0] not in {"restart", "status"}:
        print("兼容入口只支持 restart / status;其他参数请使用 testlab_stack.py")
        return 2
    return stack_main(arguments)


if __name__ == "__main__":
    sys.exit(main())
