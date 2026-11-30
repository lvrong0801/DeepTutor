# -*- coding: utf-8 -*-
"""对比 legacy 前端调用的 /api/v2 路径与测试平台后端注册的路由,输出缺口。"""
import re
import pathlib
import json

FE = pathlib.Path(r"D:\A-lvrong\PythonProject\DeepTutor\web\features\testlab\legacy")
BE = pathlib.Path(r"D:\A-lvrong\PythonProject\ai-automatic-test-platform\backend\app")

# ---------- 后端路由 ----------
router_prefix = {}  # var name -> prefix
routes = set()
method_re = re.compile(r'@router\.(get|post|put|patch|delete)\(\s*"([^"]*)"')
router_def_re = re.compile(
    r'(\w+)\s*=\s*APIRouter\(([^)]*)\)', re.S)
include_re = re.compile(r'include_router\(\s*(\w+)')
path_param_re = re.compile(r'\{[^}]+\}')

for py in BE.rglob("*.py"):
    src = py.read_text(encoding="utf-8", errors="ignore")
    for m in router_def_re.finditer(src):
        name, args = m.group(1), m.group(2)
        pm = re.search(r'prefix\s*=\s*"([^"]*)"', args)
        router_prefix[name] = pm.group(1) if pm else ""
    for m in method_re.finditer(src):
        method, path = m.group(1).upper(), m.group(2)
        # 找该装饰器上方最近的 router 变量名 —— 简化:用所有前缀尝试
        routes.add((method, path, str(py)))

# 组合前缀生成完整路由(近似:prefix 长的优先匹配)
full_routes = set()
for method, path, f in routes:
    best = ""
    for name, prefix in router_prefix.items():
        if prefix and (path.startswith(prefix) or path == prefix.strip("/")):
            if len(prefix) > len(best):
                best = prefix
    if best and path.startswith(best):
        full_routes.add((method, path[len(best):] or "/"))
    else:
        full_routes.add((method, path))

# ---------- 前端调用 ----------
call_re = re.compile(
    r'apiClient\.(get|post|put|patch|delete)\(\s*`([^`]*)`', re.S)
frontend_calls = set()
for ts in list(FE.rglob("*.ts")) + list(FE.rglob("*.tsx")):
    src = ts.read_text(encoding="utf-8", errors="ignore")
    for m in call_re.finditer(src):
        method, tmpl = m.group(1).upper(), m.group(2)
        # 去掉 ${...} 插值 -> {param}
        path = re.sub(r'\$\{[^}]*\}', '{p}', tmpl)
        path = path.split('?')[0]
        frontend_calls.add((method, path))

# ---------- 归一化对比 ----------
def norm(path):
    return re.sub(r'\{p\}', '{}', path).rstrip('/') or '/'

def norm_be(path):
    return re.sub(r'\{[^}]+\}', '{}', path).rstrip('/') or '/'

be_norm = {}
for method, path in full_routes:
    be_norm.setdefault(norm_be(path), set()).add(method)

missing, ok = [], []
for method, path in sorted(frontend_calls):
    n = norm(path)
    if n in be_norm and method in be_norm[n]:
        ok.append((method, n))
    else:
        missing.append((method, n, sorted(be_norm.get(n, []))))

print("=== 前端调用总数:", len(frontend_calls), " 后端注册路由:", len(be_norm))
print("\n=== 缺失(前端调用但后端无对应路由) ===")
for method, n, have in missing:
    print(f"  {method:7s} {n}   (同路径已有: {','.join(have) or '-'})")
print("\n缺失数:", len(missing))
