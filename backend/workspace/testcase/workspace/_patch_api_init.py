# -*- coding: utf-8 -*-
"""修补 app/api/__init__.py，注册 test_cases 路由"""
import os

BASE = r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend"
path = os.path.join(BASE, "app", "api", "__init__.py")

with open(path, encoding="utf-8") as f:
    lines = f.readlines()

log = []

# 1. 插入导入
import_done = False
for i, line in enumerate(lines):
    if line.strip() == "testcase_gen,":
        lines.insert(i + 1, "    test_cases,\n")
        import_done = True
        log.append(f"import inserted at line {i+2}")
        break
if not import_done:
    log.append("WARN: import anchor 'testcase_gen,' not found")

# 2. 插入路由注册
route_done = False
for i, line in enumerate(lines):
    if "include_router(folders.router" in line:
        lines.insert(i + 1, 'api_router.include_router(test_cases.router, tags=["测试用例管理"])\n')
        route_done = True
        log.append(f"route inserted at line {i+2}")
        break
if not route_done:
    log.append("WARN: route anchor 'include_router(folders.router' not found")

with open(path, "w", encoding="utf-8") as f:
    f.writelines(lines)

with open(os.path.join(BASE, "_patch_log.txt"), "w", encoding="utf-8") as f:
    f.write("\n".join(log))
print("\n".join(log))
