#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在压测机生成并校准四类输入，再把独立物理副本发布到20个场景。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import prompt_synth  # noqa: E402
from jd_baseline import INPUTS  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def atomic_json(path: Path, data) -> None:
    atomic_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def request_json(url, payload=None, timeout=60):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def probe_prompt(url, model, prompt, timeout=300):
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
               "max_tokens": 1, "stream": False}
    last = None
    for attempt in range(3):
        try:
            response = request_json(url, payload, timeout=timeout)
            return int((response.get("usage") or {}).get("prompt_tokens") or 0)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:1000]
            if exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"校准请求HTTP {exc.code}: {body}") from exc
            last = RuntimeError(f"校准请求HTTP {exc.code}: {body}")
        except Exception as exc:
            last = exc
        if attempt < 2:
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"校准请求重试后失败: {type(last).__name__}: {last}")


def verify_target(contract):
    target = contract["target"]
    data = request_json(target["models_url"], timeout=30)
    ids = [x.get("id") for x in data.get("data", [])]
    if target["model"] not in ids:
        raise RuntimeError(f"目标模型{target['model']!r}不在/v1/models: {ids}")
    capability = {
        "model": target["model"],
        "messages": [{"role": "user", "content": "请持续输出性能测试说明，不要提前结束。"}],
        "max_tokens": 8, "min_tokens": 8, "ignore_eos": True, "stream": False,
    }
    response = request_json(target["chat_url"], capability, timeout=60)
    usage = response.get("usage") or {}
    if int(usage.get("completion_tokens") or 0) != 8:
        raise RuntimeError(f"输出长度能力探针不符合8 tokens: usage={usage}")
    return {"model_ids": ids, "selected_model": target["model"],
            "output_control_completion_tokens": usage.get("completion_tokens")}


def calibrate_group(contract, input_tokens: int, scenes: list):
    target = contract["target"]
    directory = HERE / "calibration" / f"I{input_tokens:06d}"
    directory.mkdir(parents=True, exist_ok=True)
    final_path = directory / "calibration.json"
    lines_path = directory / "all_lines.txt"
    required = max(s["requests"] for s in scenes) + 1
    if final_path.exists() and lines_path.exists():
        record = json.loads(final_path.read_text(encoding="utf-8"))
        if record.get("sha256") == sha256(lines_path) and record.get("lines") == required:
            return record
    prompt_synth.build_prompts_file("JD", f"I{input_tokens:06d}", input_tokens,
                                    required, str(directory), force=True)
    generated = directory / f"JD_I{input_tokens:06d}.txt"
    if generated != lines_path:
        os.replace(generated, lines_path)
    record = {"input_tokens_target": input_tokens, "lines": required, "rounds": []}
    for round_id in range(5):
        lines = [line.rstrip("\n") for line in lines_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if len(lines) != required:
            raise RuntimeError(f"prompt行数异常: {len(lines)} != {required}")
        actual = probe_prompt(target["chat_url"], target["model"], lines[0])
        error = abs(actual - input_tokens) / input_tokens
        record["rounds"].append({"round": round_id, "server_prompt_tokens": actual,
                                 "relative_error": error, "sha256": sha256(lines_path)})
        print(f"[calibration] input={input_tokens} round={round_id} actual={actual} error={error:.3%}", flush=True)
        if error <= 0.03:
            break
        prompt_synth.rescale_uniform(str(lines_path), input_tokens / actual)
    else:
        raise RuntimeError(f"输入{input_tokens}校准5轮仍未进入±3%")
    record.update({"sha256": sha256(lines_path), "final_server_tokens": actual,
                   "calibration_prompt_excluded_from_measurements": True})
    atomic_json(final_path, record)
    return record


def reseed_prompt(prompt: str, seed: int) -> str:
    """保持句块多重集不变，用场景独立种子打乱，防止跨场景完整前缀复用。"""
    head, tail = prompt_synth.HEAD, prompt_synth.TAIL
    if not prompt.startswith(head) or not prompt.endswith(tail):
        raise ValueError("prompt结构与HEAD/TAIL不符，不能做场景级重排")
    body = prompt[len(head):len(prompt) - len(tail)]
    parts = prompt_synth._split_parts(body)
    random.Random(seed).shuffle(parts)
    return head + "".join(parts) + tail


def publish_datasets(contract):
    manifests = []
    for input_tokens in INPUTS:
        scenes = [s for s in contract["scenarios"] if s["input_tokens"] == input_tokens]
        calibration = calibrate_group(contract, input_tokens, scenes)
        source = HERE / "calibration" / f"I{input_tokens:06d}" / "all_lines.txt"
        lines = [line for line in source.read_text(encoding="utf-8").splitlines() if line.strip()]
        # 第0行是已发给服务端的校准探针，不进入测量，避免给实测请求预热带缓存。
        measured_lines = lines[1:]
        for scene in scenes:
            base_selected = measured_lines[:scene["requests"]]
            seed_base = (20261126 + input_tokens * 1009 + scene["output_tokens"] * 1000003)
            selected = [reseed_prompt(line, seed_base + index * 7919)
                        for index, line in enumerate(base_selected)]
            if len(selected) != scene["requests"] or len(set(selected)) != len(selected):
                raise RuntimeError(f"{scene['scenario_id']}可用prompt不足或场景内重复")
            directory = HERE / scene["plan"].rsplit("/", 1)[0] / "data"
            prompts = directory / "prompts.txt"
            manifest_path = directory / "dataset_manifest.json"
            expected_sha = hashlib.sha256(("\n".join(selected) + "\n").encode("utf-8")).hexdigest()
            if manifest_path.exists():
                old = json.loads(manifest_path.read_text(encoding="utf-8"))
                if old.get("sha256") != expected_sha:
                    raise RuntimeError(f"拒绝覆盖不同数据集: {prompts}")
            else:
                atomic_bytes(prompts, ("\n".join(selected) + "\n").encode("utf-8"))
            actual_sha = sha256(prompts)
            if actual_sha != expected_sha:
                raise RuntimeError(f"数据集SHA不一致: {prompts}")
            manifest = {"scenario_id": scene["scenario_id"], "run_id": contract["run_id"],
                        "input_tokens_target": input_tokens,
                        "output_tokens_target": scene["output_tokens"],
                        "lines": len(selected), "sha256": actual_sha,
                        "calibration_sha256": calibration["sha256"],
                        "calibration_probe_excluded": True, "read_only_after_prepare": True,
                        "scenario_seed_base": seed_base, "cross_scenario_cache_busting": True}
            atomic_json(manifest_path, manifest)
            manifests.append(manifest)
    if len({m["sha256"] for m in manifests}) != len(contract["scenarios"]):
        raise RuntimeError("跨场景数据集SHA仍有重复，拒绝发布以避免服务端缓存污染")
    return manifests


def main():
    global HERE
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(HERE))
    args = ap.parse_args()
    HERE = Path(args.root).resolve()
    contract = json.loads((HERE / "run_contract.json").read_text(encoding="utf-8"))
    if os.environ.get("JD_RUN_REMOTE") != "1":
        raise SystemExit("正式生成/校准只允许在压测机执行，需JD_RUN_REMOTE=1；本机不得直连目标")
    target = verify_target(contract)
    manifests = publish_datasets(contract)
    prepared = {"schema_version": 1, "run_id": contract["run_id"], "target": target,
                "datasets": manifests, "contract_sha256": sha256(HERE / "run_contract.json")}
    atomic_json(HERE / "prepared.ok", prepared)
    print(json.dumps({"status": "prepared", "scenarios": len(manifests),
                      "total_requests": sum(x["lines"] for x in manifests)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
