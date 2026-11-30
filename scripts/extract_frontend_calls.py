# -*- coding: utf-8 -*-
"""提取 legacy 前端所有 apiClient 调用路径(支持泛型、多行、变量 base)。"""
import re
import pathlib
import json

FE = pathlib.Path(r"D:\A-lvrong\PythonProject\DeepTutor\web\features\testlab\legacy")

call_re = re.compile(r'apiClient\s*\.\s*(get|post|put|patch|delete)(<[^>]*>)?\s*\(', re.S)
tmpl_re = re.compile(r'`([^`]*)`')
var_re = re.compile(r'const\s+(\w+)\s*=\s*`([^`]*)`')

calls = {}  # (method, normpath) -> [files]
for ts in list(FE.rglob("*.ts")) + list(FE.rglob("*.tsx")):
    src = ts.read_text(encoding="utf-8", errors="ignore")
    # 文件内变量 -> 模板(如 base = `/projects/${x}/datasets`)
    vars_ = {}
    for m in var_re.finditer(src):
        vars_[m.group(1)] = m.group(2)
    for m in call_re.finditer(src):
        method = m.group(1).upper()
        # 找调用括号后的第一个模板字符串
        rest = src[m.end():m.end() + 600]
        tm = tmpl_re.search(rest)
        if not tm:
            continue
        tmpl = tm.group(1)
        # 展开已知变量引用(一层)
        def expand(match):
            name = match.group(1)
            return vars_.get(name, match.group(0))
        tmpl = re.sub(r'\$\{(\w+)\}', expand, tmpl)
        path = re.sub(r'\$\{[^}]*\}', '{p}', tmpl)
        path = path.split('?')[0]
        if not path.startswith('/'):
            continue
        key = (method, re.sub(r'\{p\}', '{}', path))
        calls.setdefault(key, []).append(ts.name)

out = [{"method": k[0], "path": k[1], "files": sorted(set(v))} for k, v in sorted(calls.items())]
json.dump(out, open(r"D:\A-lvrong\PythonProject\DeepTutor\scripts\frontend_calls.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("total calls:", len(out))
for o in out:
    print(f"  {o['method']:7s} {o['path']}")
