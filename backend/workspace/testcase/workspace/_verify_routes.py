# -*- coding: utf-8 -*-
"""验证 test_cases 路由已注册到 app"""
import os, sys

BASE = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend"
sys.path.insert(0, BASE)
os.chdir(BASE)

from app.main import app

out = []
for r in app.routes:
    p = getattr(r, "path", "")
    if "test-cases" in p and "test-runs" not in p and "attachments" not in p:
        out.append(str(sorted(r.methods)) + " " + p)

with open(os.path.join(BASE, "_routes.txt"), "w", encoding="utf-8") as f:
    f.write("\n".join(out) if out else "NO ROUTES FOUND")
print("done")
