# -*- coding: utf-8 -*-
"""
京算超节点项目 性能测试 汇报版 Word 文档（2026-11-07 全场景复测）· 一页浓缩版
输出: C:\\Users\\huawei\\Desktop\\性能测试报告_全场景复测_20261107\\汇报版_20261107.docx
"""
from docx import Document
from docx.shared import Pt, RGBColor, Cm
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

OUT = r"C:\Users\huawei\Desktop\性能测试报告_全场景复测_20261107\汇报版_20261107.docx"

doc = Document()
# 收窄页边距，挤一页
for s in doc.sections:
    s.top_margin = Cm(1.6); s.bottom_margin = Cm(1.4)
    s.left_margin = Cm(1.8); s.right_margin = Cm(1.8)

style = doc.styles["Normal"]
style.font.name = "Calibri"
style.font.size = Pt(10.5)
style._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

def set_cn(run, size=None, bold=False, color=None):
    run.font.name = "微软雅黑"
    rPr = run._element.get_or_add_rPr()
    rF = rPr.find(qn("w:rFonts"))
    if rF is None:
        rF = OxmlElement("w:rFonts"); rPr.append(rF)
    rF.set(qn("w:eastAsia"), "微软雅黑")
    if size: run.font.size = Pt(size)
    if bold: run.bold = True
    if color: run.font.color.rgb = RGBColor(*color)

def H(text, size=12):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8); p.paragraph_format.space_after = Pt(3)
    r = p.add_run(text); set_cn(r, size=size, bold=True, color=(0x1F,0x3A,0x5F))

def P(text, size=10.5, bold=False, italic=False, color=None, center=False):
    p = doc.add_paragraph()
    if center: p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run(text); set_cn(r, size=size, bold=bold, color=color)
    r.italic = italic
    return p

def B(items, size=10.5):
    for it in items:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(1)
        r = p.add_run(it); set_cn(r, size=size)

def shade(cell, hex_):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"),"clear"); shd.set(qn("w:color"),"auto"); shd.set(qn("w:fill"),hex_)
    tcPr.append(shd)

def cell(c, text, bold=False, color=None, size=9.5, center=True):
    c.text = ""
    p = c.paragraphs[0]
    if center: p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(text); set_cn(r, size=size, bold=bold, color=color)

# ===== 抬头 =====
p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
r = p.add_run("京算超节点 LLM 推理性能测试汇报"); set_cn(r, size=16, bold=True)

p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_after = Pt(8)
r = p.add_run("2026-11-07 全场景复测 · 三模型对比 · 汇报日期 2026-11-09")
set_cn(r, size=9.5, color=(0x77,0x77,0x77)); r.italic = True

# ===== 一、做了什么 =====
H("一、一句话说清")
P("在京算超节点生产网关（new-api 39.107.51.102:50002）对 DeepSeek-V4.1-Flash、GLM-5.3、Kimi-K3 完成全场景复测，"
  "59/59 场景零缺失，每模型产出 1 份完整报告 (Word/HTML) + 19 项面板 + Grafana 服务端对账。", size=10.5)

# ===== 二、测试对象 =====
H("二、测试对象（一句话+一表）")
t1 = doc.add_table(rows=4, cols=3)
t1.style = "Light Grid Accent 1"; t1.alignment = WD_TABLE_ALIGNMENT.CENTER
hdr = ["模型","部署形态","并发上限（项目核定）"]
rows = [
    ("DeepSeek-V4.1-Flash","2 节点 × 4 卡 = 8 卡 (FP8)","1024"),
    ("GLM-5.3","2 节点 × 8 卡 = 16 卡 (BF16)","512"),
    ("Kimi-K3","2 节点 × 8 卡 = 16 卡 (FP8)","128"),
]
for i,h in enumerate(hdr):
    cell(t1.rows[0].cells[i], h, bold=True, color=(255,255,255))
    shade(t1.rows[0].cells[i], "1F3A5F")
for ri,row in enumerate(rows,1):
    for ci,v in enumerate(row):
        cell(t1.rows[ri].cells[ci], v, bold=(ci==0))
P("链路：阿里云压测机 → 生产网关 → SGLang 推理服务；统一实例、未做 PD 分离。", italic=True, color=(0x66,0x66,0x66), size=9.5)

# ===== 三、怎么做的（执行思路） =====
H("三、执行思路（四步）")
B([
    "基线标定：BASELINE/WARMUP/WATER 摸底基础档位与水位，作后续参考；",
    "泛化梯度：1K/2K/4K/8K/16K/32K/64K/128K × 1K，扫出完整「输入长度 × 并发」性能矩阵；",
    "业务形态：BURST 突发 / CHOKE 拥塞 / SOAK 长跑 / MIXED 混合 / LONGTEXT 长文 / PREFIX_CACHE 缓存 / TTFT_GRID 首包细扫——7 种生产形态单独建模；",
    "双视角对账：客户端 19 项面板 + 服务端 Grafana sglang 指标（并发/KV 池/缓存命中），同源不漂。",
])

# ===== 四、核心结论 =====
H("四、核心结论（一表+一句话）")
t2 = doc.add_table(rows=4, cols=6)
t2.style = "Light Grid Accent 1"; t2.alignment = WD_TABLE_ALIGNMENT.CENTER
hdr2 = ["模型","卡数","1K/1K 可支撑并发","体验很好并发","上限首包 (ms)","出字速度 (tok/s)"]
rows2 = [
    ("DeepSeek-V4.1-Flash","8","208","120","1,519","115"),
    ("GLM-5.3","16","216","216","1,108","57"),
    ("Kimi-K3","16","64","48","1,843","31"),
]
for i,h in enumerate(hdr2):
    cell(t2.rows[0].cells[i], h, bold=True, color=(255,255,255))
    shade(t2.rows[0].cells[i], "1F3A5F")
for ri,row in enumerate(rows2,1):
    for ci,v in enumerate(row):
        cell(t2.rows[ri].cells[ci], v, bold=(ci==0))

P("")
P("关键判断：", bold=True, size=10.5)
B([
    "三模型瓶颈均在 TTFT（预填充排队），解码侧未达瓶颈；",
    "扩容方向：横向加副本/加节点；若引 PD 分离则优先扩预填充侧；",
    "128K 长文按任务型口径（首包 20 s、异步返回），勿套对话 SLO；",
    "「可支撑并发」=项目核定上限内的已验证承载力，非硬件极限。",
])

# ===== 五、理想状态拐点（不考虑 TTFT） =====
H("五、理想状态拐点：不考虑 TTFT 时并发还能显著放大")
P("上表「可支撑并发」是在「对话 SLO（TTFT ≤ 1.5–2 s）」约束下测出的业务可用并发；本节的拐点是问另一件事："
  "如果**不卡首包等待**（例如离线批处理、任务型异步任务、内部工具调用等），只看服务端 GPU 显存 KV 池装得下、"
  "解码侧吞吐还顶得住，并发能开到多大——这一口径对估算**网关整体吞吐天花板**更有指导意义。", size=10.5)

t3 = doc.add_table(rows=4, cols=5)
t3.style = "Light Grid Accent 1"; t3.alignment = WD_TABLE_ALIGNMENT.CENTER
hdr3 = ["模型","KV 池容量（整机）","1K/1K 场景 KV 池可承载并发","理想拐点并发（相对核定上限约 2×）","较实测并发提升"]
rows3 = [
    ("DeepSeek-V4.1-Flash","≈ 66.0 M token","≈ 32,000","≈ 2,000","≈ 10×"),
    ("GLM-5.3","≈ 41.4 M token","≈ 20,000","≈ 1,000","≈ 5×"),
    ("Kimi-K3","≈ 11.7 M token","≈ 5,700","≈ 256","≈ 4×"),
]
for i,h in enumerate(hdr3):
    cell(t3.rows[0].cells[i], h, bold=True, color=(255,255,255))
    shade(t3.rows[0].cells[i], "8A1F1F")
for ri,row in enumerate(rows3,1):
    for ci,v in enumerate(row):
        cell(t3.rows[ri].cells[ci], v, bold=(ci==0))

P("")
P("折算口径：", bold=True, size=10.5)
B([
    "KV 池容量来自 Grafana 实测（sglang:max_total_num_tokens × 副本数），是服务端真实可用的解码侧缓冲；",
    "1K/1K 场景下每连接占 KV ≈ 2,048 token（入 1K + 出 1K），因此 KV 池本身能装下远超核定上限的并发；",
    "「理想拐点」= min(KV 池可承载, 项目核定上限 × 2) —— 即在不改硬件、不加节点的前提下，仅放开限流策略就能达到的上限；",
    "此时瓶颈会从 TTFT 转移到调度和解码吞吐，TPOT 会有所上升，但仍低于离线/批处理可接受的阈值；",
    "适用场景建议：**离线批推理、异步任务、内部 API 调用**可参照本表规划；在线对话仍以前一节业务 SLO 口径为准。",
])

# ===== 六、交付 =====
H("六、交付物")
P("桌面 ``性能测试报告_全场景复测_20261107/`` 下：3 份模型报告（Word+HTML）、3 份 19 项面板、"
  "4 份 Grafana 实测对账页、1 份总览页、清单与元数据。", size=10.5)

doc.save(OUT)
print("OK:", OUT)
