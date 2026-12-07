#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为A/B两臂两轮生成80份独立数据，并分别校准真实服务端Token。"""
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


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_bytes(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp"); temp.write_bytes(data); os.replace(temp, path)


def atomic_json(path, data):
    atomic_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def request_json(url, api_key=None, payload=None, timeout=60):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def probe_prompt(arm, prompt, timeout=300):
    payload = {"model": arm["model"], "messages": [{"role": "user", "content": prompt}],
               "max_tokens": 1, "stream": False}
    last = None
    for attempt in range(3):
        try:
            response = request_json(arm["chat_url"], arm.get("api_key"), payload, timeout)
            return int((response.get("usage") or {}).get("prompt_tokens") or 0)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:800]
            if exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"校准HTTP {exc.code}: {body}") from exc
            last = RuntimeError(f"校准HTTP {exc.code}: {body}")
        except Exception as exc:
            last = exc
        if attempt < 2:
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"校准失败: {type(last).__name__}: {last}")


def verify_arm(arm):
    data = request_json(arm["models_url"], arm.get("api_key"), timeout=30)
    ids = [x.get("id") for x in data.get("data", [])]
    if arm["model"] not in ids:
        raise RuntimeError(f"模型{arm['model']}不在{arm['name']}模型列表: {ids}")
    response = request_json(arm["chat_url"], arm.get("api_key"), {
        "model": arm["model"], "messages": [{"role": "user", "content": "持续输出，不要提前结束。"}],
        "max_tokens": 8, "min_tokens": 8, "ignore_eos": True, "stream": False}, timeout=60)
    if int((response.get("usage") or {}).get("completion_tokens") or 0) != 8:
        raise RuntimeError(f"{arm['name']}输出长度能力探针失败: {response.get('usage')}")
    return {"model_ids": ids, "output_control_ok": True}


def reseed_prompt(prompt, seed):
    head, tail = prompt_synth.HEAD, prompt_synth.TAIL
    if not prompt.startswith(head) or not prompt.endswith(tail):
        raise ValueError("prompt结构不符")
    body = prompt[len(head):len(prompt) - len(tail)]
    parts = prompt_synth._split_parts(body)
    random.Random(seed).shuffle(parts)
    return head + "".join(parts) + tail


def calibrate(contract, arm_name, input_tokens, required):
    arm = contract["arms"][arm_name]
    directory = HERE / "calibration" / arm_name / f"I{input_tokens:06d}"
    directory.mkdir(parents=True, exist_ok=True)
    final_path, lines_path = directory / "calibration.json", directory / "all_lines.txt"
    if final_path.exists() and lines_path.exists():
        record = json.loads(final_path.read_text(encoding="utf-8"))
        if record.get("sha256") == sha256(lines_path) and record.get("lines") == required:
            return record
    prompt_synth.build_prompts_file(f"JD{arm_name}", f"I{input_tokens:06d}", input_tokens,
                                    required, str(directory), force=True)
    generated = directory / f"JD{arm_name}_I{input_tokens:06d}.txt"
    os.replace(generated, lines_path)
    record = {"arm": arm_name, "input_tokens_target": input_tokens, "lines": required, "rounds": []}
    for round_id in range(5):
        lines = [x for x in lines_path.read_text(encoding="utf-8").splitlines() if x.strip()]
        actual = probe_prompt(arm, lines[0])
        error = abs(actual - input_tokens) / input_tokens
        record["rounds"].append({"round": round_id, "server_prompt_tokens": actual,
                                 "relative_error": error, "sha256": sha256(lines_path)})
        print(f"[calibrate] {arm_name}/I{input_tokens} round={round_id} actual={actual} error={error:.3%}", flush=True)
        if error <= 0.03:
            break
        prompt_synth.rescale_uniform(str(lines_path), input_tokens / actual)
    else:
        raise RuntimeError(f"{arm_name}/I{input_tokens}校准未收敛")
    record.update({"sha256": sha256(lines_path), "final_server_tokens": actual})
    atomic_json(final_path, record)
    return record


def publish(contract):
    manifests = []
    for arm_name in ("A", "B"):
        for input_tokens in INPUTS:
            scenes = [s for s in contract["scenarios"] if s["input_tokens"] == input_tokens]
            required = max(s["requests"] for s in scenes) + 1
            calibration = calibrate(contract, arm_name, input_tokens, required)
            source = HERE / "calibration" / arm_name / f"I{input_tokens:06d}" / "all_lines.txt"
            lines = [x for x in source.read_text(encoding="utf-8").splitlines() if x.strip()][1:]
            for round_index, round_id in enumerate(("round-01", "round-02"), 1):
                for scene in scenes:
                    seed_base = (20261126 + input_tokens * 1009 + scene["output_tokens"] * 1000003
                                 + (ord(arm_name) - 64) * 1000000007 + round_index * 10000019)
                    selected = [reseed_prompt(line, seed_base + i * 7919)
                                for i, line in enumerate(lines[:scene["requests"]])]
                    directory = HERE / "scenarios" / scene["scenario_id"] / "data"
                    prompts = directory / f"{round_id}-{arm_name}-prompts.txt"
                    data = ("\n".join(selected) + "\n").encode("utf-8")
                    digest = hashlib.sha256(data).hexdigest()
                    manifest_path = directory / f"{round_id}-{arm_name}-dataset.json"
                    if manifest_path.exists():
                        old = json.loads(manifest_path.read_text(encoding="utf-8"))
                        if old.get("sha256") != digest:
                            raise RuntimeError(f"拒绝覆盖不同数据: {prompts}")
                    else:
                        atomic_bytes(prompts, data)
                    manifest = {"run_id": contract["run_id"], "scenario_id": scene["scenario_id"],
                                "round_id": round_id, "arm": arm_name, "lines": len(selected),
                                "sha256": sha256(prompts), "calibration_sha256": calibration["sha256"],
                                "scenario_seed_base": seed_base, "calibration_probe_excluded": True}
                    if manifest["sha256"] != digest:
                        raise RuntimeError("数据集SHA不一致")
                    atomic_json(manifest_path, manifest)
                    manifests.append(manifest)
    if len(manifests) != 80 or len({x["sha256"] for x in manifests}) != 80:
        raise RuntimeError(f"80份数据隔离失败: size={len(manifests)} unique={len({x['sha256'] for x in manifests})}")
    return manifests


def main():
    global HERE
    parser = argparse.ArgumentParser(); parser.add_argument("--root", default=str(HERE)); args = parser.parse_args()
    HERE = Path(args.root).resolve()
    if os.environ.get("JD_RUN_REMOTE") != "1":
        raise SystemExit("只允许在压测机执行校准，需JD_RUN_REMOTE=1")
    contract = json.loads((HERE / "abba_contract.json").read_text(encoding="utf-8"))
    targets = {name: verify_arm(arm) for name, arm in contract["arms"].items()}
    datasets = publish(contract)
    atomic_json(HERE / "prepared.ok", {"run_id": contract["run_id"], "targets": targets,
                "contract_sha256": sha256(HERE / "abba_contract.json"), "datasets": datasets})
    print(json.dumps({"status": "prepared", "datasets": len(datasets),
                      "unique_sha256": len({x["sha256"] for x in datasets})}))


if __name__ == "__main__":
    main()
