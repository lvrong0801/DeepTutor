#!/usr/bin/env python3
"""Initialize a new, explicitly owned TestLab schema or verify existing migrations."""
from __future__ import annotations

import argparse
import asyncio
from getpass import getpass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deeptutor.runtime.testlab_migrations import initialization_message, initialize_business_database


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true", help="Create the business baseline for an empty database")
    parser.add_argument("--password-stdin", action="store_true", help="Read the initial admin password from one stdin line")
    args = parser.parse_args()
    if not args.initialize:
        parser.error("must explicitly specify --initialize")
    password = ""
    if args.password_stdin:
        password = input().rstrip("\r\n")
    else:
        password = getpass("Initial administrator password (at least 12 characters): ")
        if password != getpass("Repeat the initial administrator password: "):
            parser.error("passwords do not match")
    try:
        asyncio.run(initialize_business_database(new_database=True, admin_password=password))
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    print(initialization_message())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
