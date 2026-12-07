# -*- coding: utf-8 -*-
"""打包 perftest 场景到 server_bundle_scenarios,并把 dataset_path 改写为相对脚本目录解析。"""
import os
import re
import shutil

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "PR-1")
BUNDLE = os.path.join(ROOT, "server_bundle_scenarios")

PATCH = '''

# [server-migration] dataset_path resolve relative to this script's directory
if CONFIG.get("dataset_path") == "DATASET_PLACEHOLDER":
    CONFIG["dataset_path"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dataset_prompts.txt")
'''

# raw text in file looks like: \"dataset_path\": \"D:\\\\...\\\\dataset_prompts.txt\"
FIND = re.compile(r'\\"dataset_path\\": \\".*?dataset_prompts\.txt\\"')
REPL = r'\\"dataset_path\\": \\"DATASET_PLACEHOLDER\\"'

if os.path.exists(BUNDLE):
    # 只清场景子目录,保留 setup_env.sh 等辅助脚本
    for e in os.listdir(BUNDLE):
        if e.startswith("PS-"):
            shutil.rmtree(os.path.join(BUNDLE, e))
os.makedirs(BUNDLE, exist_ok=True)

count = patched = 0
for entry in sorted(os.listdir(SRC)):
    sdir = os.path.join(SRC, entry)
    src = os.path.join(sdir, "perf_test.py")
    if not (os.path.isdir(sdir) and os.path.exists(src)):
        continue
    dst = os.path.join(BUNDLE, entry)
    os.makedirs(dst, exist_ok=True)
    code = open(src, "r", encoding="utf-8").read()
    ds = os.path.join(sdir, "dataset_prompts.txt")
    if os.path.exists(ds):
        new, n = FIND.subn(REPL, code)
        if n == 1:
            m = re.search(r'(^THRESHOLDS = .*\n)', new, re.M)
            new = new[:m.end()] + PATCH + new[m.end():]
            patched += 1
        else:
            print("WARN regex-miss", entry)
        code = new
        shutil.copy2(ds, os.path.join(dst, "dataset_prompts.txt"))
    open(os.path.join(dst, "perf_test.py"), "w", encoding="utf-8", newline="\n").write(code)
    count += 1

print("scenarios:", count, "patched:", patched)
