"""KIMI c10/c11 补跑收尾: 远端 -> 本地拉回 7 场景的 c10/c11, 然后重生成 report_KIMI.html/docx。
用法: python _pull_kimi_c10c11.py [--report]
"""
import sys
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from creds import ssh_client

OUT_REMOTE = "/root/perftest/all_v2/results_all_v2_20261107"
LOCAL = HERE / "results_all_v2_20261107"
SCENARIOS = [
    "S-KIMI-GEN_1K_1K", "S-KIMI-GEN_2K_2K", "S-KIMI-GEN_4K_4K", "S-KIMI-GEN_8K_1K",
    "S-KIMI-GEN_16K_1K", "S-KIMI-GEN_32K_1K", "S-KIMI-GEN_64K_1K",
]
DESKTOP = Path(r"C:/Users/huawei/Desktop/性能测试报告_全场景复测_20261107")

cli = ssh_client()
sftp = cli.open_sftp()

# 顺带把 sweep_summary.json 里可能存在的 merged 元信息刷新不需要 —— c10/c11 是单 key 直跑
pulled = 0
for sid in SCENARIOS:
    d = LOCAL / sid
    d.mkdir(exist_ok=True)
    for c in (10, 11):
        rp = f"{OUT_REMOTE}/{sid}/c{c}.json"
        lp = d / f"c{c}.json"
        try:
            sftp.get(rp, str(lp))
            js = json.loads(lp.read_text(encoding="utf-8"))
            n = js.get("metrics", {}).get("completed") or js.get("flat", {}).get("total_requests", "?")
            print(f"[pull] {sid}/c{c}.json  requests={n}")
            pulled += 1
        except FileNotFoundError:
            print(f"[MISS] {sid}/c{c}.json 远端不存在!")
sftp.close()
cli.close()
print(f"[done] pulled {pulled} files")

if "--report" in sys.argv:
    import subprocess
    venv_py = r"D:/A-lvrong/PythonProject/DeepTutor/.venv/Scripts/python.exe"
    for fmt in ("html", "docx"):
        subprocess.run([venv_py, str(HERE / "client_report.py"),
                        "--results", str(LOCAL),
                        "--meta", str(HERE / "report_meta.json"),
                        "--out", str(DESKTOP),
                        "--models", "KIMI", "--format", fmt], check=True)
    print("[done] report_KIMI.html / .docx 已重生成")
