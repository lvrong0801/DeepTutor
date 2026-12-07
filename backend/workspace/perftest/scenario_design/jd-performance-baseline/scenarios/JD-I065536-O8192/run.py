#!/usr/bin/env python3
# 独立场景入口；共享库只读，所有写入限定在本场景attempt目录。
import os
import sys
from pathlib import Path
SCENARIO_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCENARIO_DIR.parent.parent / "lib"))
from scenario_entry import main
if __name__ == "__main__":
    os.chdir(SCENARIO_DIR)
    main(SCENARIO_DIR)
