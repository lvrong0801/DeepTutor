from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / "perftest"))

import creds  # type: ignore  # noqa: E402
from performance.make_v6_plans import _json_write  # noqa: E402
from performance.run_remote_v6 import RemoteV6, success_rate  # noqa: E402
from performance.convert_results import production_panel  # noqa: E402

TIERS = (1, 2, 4, 8, 16, 32, 64, 128, 200)
SIZES = ((640, 420), (1280, 960), (1920, 1080), (2560, 1440), (4096, 2160))


def image_data_url(width: int, height: int) -> str:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    left = int(width * 0.2)
    top = int(height * 0.15)
    right = int(width * 0.8)
    bottom = int(height * 0.8)
    draw.ellipse((left, top, right, bottom), fill="#d82727", outline="black", width=max(2, width // 300))
    draw.text((int(width * 0.3), int(height * 0.86)), f"RED CIRCLE {width}x{height}", fill="black")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def plan_for(name: str, concurrency: int, image: str, target_dir: Path, remote_root: str) -> dict[str, Any]:
    sid = f"S-KIMI_PRO-MM-PERF-{name}"
    number = concurrency * 4
    prompt = "请简要说明图片中的颜色和几何图形，不要输出分析过程。"
    rows = []
    for index in range(number):
        rows.append({
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": image}},
                {"type": "text", "text": f"第{index}条独立请求。{prompt}"},
            ]}],
            "max_completion_tokens": 128,
        })
    local_prompt = target_dir / "prompts" / f"{name}-C{concurrency}.jsonl"
    local_prompt.parent.mkdir(parents=True, exist_ok=True)
    local_prompt.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return {
        "sid": sid,
        "scenario": name,
        "model_key": "KIMI_PRO",
        "model": creds.MODEL_IDS["KIMI_PRO"],
        "url": creds.GW_CHAT,
        "api_key": creds.PROD_KEY,
        "outputs_dir": remote_root + "/results",
        "concurrency": concurrency,
        "number": number,
        "requests": number,
        "requests_policy": "fixed_per_tier",
        "duration": 86400,
        "read_timeout": 1800,
        "min_success_ratio": 1.0,
        "max_tokens": 128,
        "max_prompt_length": 262144,
        "prompt_file": remote_root + "/prompts/" + local_prompt.name,
        "prompt_lines": number,
    }


def prepare(out_dir: Path, remote_root: str) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    cache: dict[tuple[int, int], str] = {}
    for width, height in SIZES:
        image = image_data_url(width, height)
        cache[(width, height)] = image
        plan = plan_for(f"SIZE-{width}x{height}", 1, image, out_dir, remote_root)
        plan["ok_gate"] = "review_only_ttft_latency_trend_not_quantified_in_sheet2"
        _json_write(out_dir / "plans" / f"{plan['sid']}-C1.json", plan)
        cases.append({"sid": plan["sid"], "scenario": plan["scenario"], "concurrency": 1, "number": 4, "width": width, "height": height, "gate": "review", "plan_relative": f"plans/{plan['sid']}-C1.json"})
    image = cache[(1920, 1080)]
    for concurrency in TIERS:
        plan = plan_for("CONCURRENT", concurrency, image, out_dir, remote_root)
        plan["ok_gate"] = "success_rate_100pct"
        _json_write(out_dir / "plans" / f"{plan['sid']}-C{concurrency}.json", plan)
        cases.append({"sid": plan["sid"], "scenario": plan["scenario"], "concurrency": concurrency, "number": concurrency * 4, "width": 1920, "height": 1080, "gate": "strict_100", "plan_relative": f"plans/{plan['sid']}-C{concurrency}.json"})
    manifest = {"remote_root": remote_root, "model": creds.MODEL_IDS["KIMI_PRO"], "endpoint": creds.GW_CHAT, "cases": cases}
    _json_write(out_dir / "manifest.json", manifest)
    (out_dir / "v6_tier_runner.py").write_bytes((ROOT / "performance" / "v6_tier_runner.py").read_bytes())
    (out_dir / "remote_preflight.py").write_bytes((ROOT / "performance" / "remote_preflight.py").read_bytes())
    return manifest


def metric(tier: dict[str, Any], flat: str, source: str) -> Any:
    return (tier.get("flat") or {}).get(flat, (tier.get("metrics") or {}).get(source))


def convert(manifest: dict[str, Any], results_root: Path) -> dict[str, Any]:
    results = []
    for case in manifest["cases"]:
        concurrency = case["concurrency"]
        result_path = results_root / case["sid"] / f"c{concurrency}.json"
        if case["gate"] == "strict_100":
            no = f"MM-PERF-CONCURRENT-C{concurrency}"
        else:
            no = f"MM-PERF-SIZE-{case['width']}x{case['height']}"
        base = {
            "no": no, "name": f"带图性能 {case['scenario']} / C{concurrency}", "cat": "performance", "pri": "L1",
            "dur_ms": 0, "http": [],
            "extra": {"concurrency": concurrency, "requested_number": case["number"], "image": {"width": case["width"], "height": case["height"]}, "result_file": str(result_path)},
        }
        if not result_path.is_file():
            base.update({"ok": None, "detail": "未执行完成，不能判通过", "extra": {**base["extra"], "status": "missing"}})
            results.append(base)
            continue
        tier = json.loads(result_path.read_text(encoding="utf-8"))
        rate = success_rate(tier)
        values = {
            "total_requests": metric(tier, "total_requests", "Total Requests"),
            "success_rate_pct": rate,
            "ttft_avg_ms": metric(tier, "ttft_avg_ms", "Avg TTFT (ms)"),
            "tpot_avg_ms": metric(tier, "tpot_avg_ms", "Avg TPOT (ms)"),
            "latency_avg_ms": round(metric(tier, "latency_avg_s", "Avg Latency (s)") * 1000) if metric(tier, "latency_avg_s", "Avg Latency (s)") is not None else None,
            "rps": metric(tier, "rps", "Req Throughput (req/s)"),
            "raw_metrics": tier.get("metrics") or {},
        }
        base["extra"].update(values)
        base["extra"]["production_panel_19"] = production_panel(tier)
        base["dur_ms"] = round(float(tier.get("wall_s") or 0) * 1000)
        if case["gate"] == "strict_100":
            ok = rate is not None and rate >= 100 and str(tier.get("status", "")).startswith("completed")
            base.update({"ok": ok, "detail": f"带图并发成功率={rate}%（要求100%）"})
        else:
            base.update({"ok": None, "detail": f"尺寸梯度测量：TTFT={values['ttft_avg_ms']}ms、latency={values['latency_avg_ms']}ms；原表未量化线性增幅，需评审"})
        results.append(base)
    return {"endpoint": manifest["endpoint"], "model": manifest["model"], "model_scope": "Sheet2 带图性能、尺寸梯度和并发", "results": results, "pending": []}


def main() -> int:
    parser = argparse.ArgumentParser(description="压测机执行 Sheet2 带图性能、图片尺寸梯度和并发，不在本地施压")
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--remote-root", required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--convert-only", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--sizes-only", action="store_true", help="仅执行五个图片尺寸档")
    args = parser.parse_args()
    work = Path(args.work_dir).resolve()
    if args.convert_only:
        manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
        report = convert(manifest, work / "results")
        _json_write(work / "vision_results.json", report)
        print(f"MM_PERF_RESULTS={work / 'vision_results.json'}")
        return 0
    manifest = prepare(work, args.remote_root)
    if args.sizes_only:
        manifest["cases"] = [case for case in manifest["cases"] if case["scenario"].startswith("SIZE-")]
        _json_write(work / "manifest.json", manifest)
    if args.prepare_only:
        print(f"prepared={len(manifest['cases'])}; work={work}")
        return 0
    if not args.execute:
        raise SystemExit("需要显式 --execute")
    results_root = work / "results"
    remote = RemoteV6(args.remote_root)
    try:
        remote.assert_no_running()
        remote.upload(work)
        remote.preflight(manifest["cases"][0]["plan_relative"])
        for case in manifest["cases"]:
            scenario = {"sid": case["sid"], "scenario": case["scenario"], "name": case["scenario"]}
            tier = remote.run_tier(scenario, case, results_root)
            if case["gate"] == "strict_100" and (success_rate(tier) or 0) < 100:
                print(f"MM_PERF_EARLY_STOP C{case['concurrency']} success={success_rate(tier)}", flush=True)
                break
    finally:
        remote.close()
    report = convert(manifest, results_root)
    _json_write(work / "vision_results.json", report)
    print(f"MM_PERF_RESULTS={work / 'vision_results.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
