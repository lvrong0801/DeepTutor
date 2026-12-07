# -*- coding: utf-8 -*-
"""把 server_bundle_scenarios 里所有场景的 url/api_key 一键切换到生产入口。
用法: python repoint_bundle.py <生产URL> <生产API_KEY>
例:  python repoint_bundle.py https://prod.example.com/v1/chat/completions sk-xxxx
只改 server_bundle_scenarios/ 下的打包副本,不动 PR-1/ 原始脚本。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
BUNDLE = os.path.join(ROOT, "server_bundle_scenarios")

if len(sys.argv) != 3:
    print(__doc__)
    sys.exit(1)

url, key = sys.argv[1], sys.argv[2]
if not url.startswith("http"):
    url = "http://" + url
if not url.rstrip("/").endswith("/chat/completions"):
    url = url.rstrip("/") + "/chat/completions"

# 原始文本里 JSON 是转义态: \"url\": \"http://...\"
URL_RE = re.compile(r'\\"url\\": \\"[^\\"]*\\"')
KEY_RE = re.compile(r'\\"api_key\\": \\"[^\\"]*\\"')
URL_TO = r'\\"url\\": \\"' + url.replace("\\", "\\\\") + r'\\"'
KEY_TO = r'\\"api_key\\": \\"' + key + r'\\"'

# new-api 网关模型名大小写敏感,生产网关注册的是大写驼峰名
MODEL_MAP = {
    "glm-5.3": "GLM-5.3",
    "kimi-k3": "Kimi-K3",
    "deepseek-v4.1-flash": "Deepseek-V4.1-Flash",
}

n_files = n_url = n_key = n_model = 0
for entry in sorted(os.listdir(BUNDLE)):
    f = os.path.join(BUNDLE, entry, "perf_test.py")
    if not os.path.isfile(f):
        continue
    code = open(f, "r", encoding="utf-8").read()
    new, a = URL_RE.subn(URL_TO, code)
    new, b = KEY_RE.subn(KEY_TO, new)
    m_cnt = 0
    for low, exact in MODEL_MAP.items():
        new, c = re.subn(
            r'\\"model\\": \\"' + re.escape(low) + r'\\"',
            r'\\"model\\": \\"' + exact + r'\\"', new)
        m_cnt += c
    if a or b or m_cnt:
        open(f, "w", encoding="utf-8", newline="\n").write(new)
        n_files += 1
        n_url += a
        n_key += b
        n_model += m_cnt
        print(entry, f"url={a} key={b} model={m_cnt}")
print(f"done: {n_files} scripts repointed -> {url}")
assert n_url == n_key, "url/key 替换数不一致,检查替换是否完全"
