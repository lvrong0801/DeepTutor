# -*- coding: utf-8 -*-
"""修补 TestCaseInfo 的 datetime 字段为 Optional"""
import os, re

BASE = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend"
path = os.path.join(BASE, "app", "schemas", "test_case.py")

with open(path, encoding="utf-8") as f:
    content = f.read()

content = content.replace(
    "    created_at: datetime",
    "    created_at: Optional[datetime] = None",
)
content = content.replace(
    "    updated_at: datetime",
    "    updated_at: Optional[datetime] = None",
)

with open(path, "w", encoding="utf-8") as f:
    f.write(content)

# 验证
with open(path, encoding="utf-8") as f:
    new = f.read()
ok = "updated_at: Optional[datetime]" in new and "created_at: Optional[datetime]" in new
print("patched OK" if ok else "PATCH FAILED")
