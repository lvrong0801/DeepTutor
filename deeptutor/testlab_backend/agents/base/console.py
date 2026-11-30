"""控制台兼容:Windows 默认 GBK,打印 emoji/特殊字符会抛 UnicodeEncodeError"""

import sys


def fix_console_encoding() -> None:
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
