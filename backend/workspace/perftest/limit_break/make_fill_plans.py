"""生成 3 个补测 plan, 9 点前跑完:
A. S-GLM-WATER_DS-RETRY c256  (5 key 池化第 2 个数据点)
B. S-KIMI-WATER_DS-LIMIT c128  (KIMI-DS 起步档, 对齐 KIMI-AGENT c128)
C. S-DS-WATER_DS-LIMIT c160/c192 (DS-DS 起步档, 对齐 DS-AGENT 起点)

策略: 不跑 adaptive 爬坡, 3 个 mini plan 单档/双档顺序串行, 防止端口冲突.
"""
import json, pathlib, shutil

ROOT = pathlib.Path(__file__).parent
OUT = ROOT / "plans_fill"
OUT.mkdir(exist_ok=True)

# 公用字段从已有 plan 拷贝 (保证 base_url/max_tokens/duration/number/system 一致)
def clone(src: pathlib.Path, override: dict) -> dict:
    j = json.loads(src.read_text(encoding='utf-8'))
    j.update(override)
    return j

# A. GLM RETRY c256
glm_retry_src = ROOT / "plans_retry" / "S-GLM-WATER_DS-RETRY.json"
j_glm = clone(glm_retry_src, {"tiers": [256]})
(OUT / "A-S-GLM-WATER_DS-RETRY-c256.json").write_text(
    json.dumps(j_glm, ensure_ascii=False, indent=2), encoding='utf-8')

# B. KIMI-DS c128
kimi_ds_src = ROOT / "plans" / "KIMI" / "S-KIMI-WATER_DS-LIMIT.json"
j_kimi = clone(kimi_ds_src, {"tiers": [128]})
(OUT / "B-S-KIMI-WATER_DS-LIMIT-c128.json").write_text(
    json.dumps(j_kimi, ensure_ascii=False, indent=2), encoding='utf-8')

# C. DS-DS c160 + c192 (单 plan 双档, adaptive 顺序跑)
ds_ds_src = ROOT / "plans" / "DS" / "S-DS-WATER_DS-LIMIT.json"
j_ds = clone(ds_ds_src, {"tiers": [160, 192]})
(OUT / "C-S-DS-WATER_DS-LIMIT-c160-c192.json").write_text(
    json.dumps(j_ds, ensure_ascii=False, indent=2), encoding='utf-8')

for p in sorted(OUT.glob('*.json')):
    print(p.name, 'tiers=', json.loads(p.read_text(encoding='utf-8'))['tiers'])
