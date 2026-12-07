"""直接从 water_report_KIMI.html 抽 AGENT 形态所有档位的数据."""
import re
from pathlib import Path

p = Path(r"C:/Users/huawei/Desktop/water_30_50_70_90_report_20261109/water_report_KIMI.html")
s = p.read_text(encoding="utf-8")

# 按 <hr> 切,第二段是 AGENT
sections = s.split('<hr')
print(f"共 {len(sections)} 段 (DS / AGENT 两块)")

for i, seg in enumerate(sections):
    # 找形态标题
    m = re.search(r'(DS 形态|AGENT 形态)[^<]*', seg)
    if not m: continue
    title = m.group(0)
    # 表头
    heads = re.findall(r'<th class="conc">c(\d+)</th>', seg)
    print(f"\n=== {title} ===")
    print(f"  档位: {heads}")
    # 拿指标行
    rows = re.findall(r'<tr><td class="metric">([^<]+)</td><td class="unit">([^<]*)</td>((?:<td[^>]*>[^<]*</td>)+)</tr>', seg)
    print(f"  共 {len(rows)} 个指标")
    # 只挑关键指标
    targets = ("总请求", "失败", "错误率", "吞吐", "输出吞吐", "输入吞吐", "总吞吐",
               "生成速率", "平均 TTFT", "P95", "生成 tokens", "测试窗口", "输入 tokens 平均", "输出 tokens 平均")
    sel = {n: re.findall(r'<td[^>]*>([^<]*)</td>', cells) for n, u, cells in rows if n in targets}
    for n in targets:
        if n in sel:
            print(f"  {n:<16} {sel[n]}")
