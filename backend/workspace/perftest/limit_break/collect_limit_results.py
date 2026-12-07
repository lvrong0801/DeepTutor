"""本轮三模型完成情况与 Grafana 对齐；不发起模型请求、不改远端数据。"""
from __future__ import annotations

import argparse
import os
import base64
import contextlib
import io
import json
import re
import shlex
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# 正式 deliverables 在项目根 output/；ROOT.parent 才是 workspace/。
WORKSPACE = ROOT.parents[2] if len(ROOT.parents) > 2 else ROOT
sys.path.insert(0, str(ROOT))
from creds import ssh_client, sudo_exec  # noqa: E402
sys.path.insert(0, str(HERE / "runtime"))
import grafana_embed as g  # noqa: E402
import validate_tier as vt  # noqa: E402

REMOTE_ROOT = os.environ.get("LIMIT_RESULTS_ROOT", "/root/perftest/all_v2/results_kimi_pro_fixed_io_20261123")
MODEL_GROUP = {"DS": "DS", "KIMI": "KIMI", "KIMI_PRO": "KIMI_PRO"}
SENTINEL = "__PROCS__"


def server_summary(js: dict) -> dict:
    """新采集器保留原始序列；老汇总若已明确比例语义则保持原值。"""
    return dict(js.get("summary") or {})


def gpu_card_means(js: dict, metric: str) -> int:
    return len((js.get("summary") or {}).get(metric) or [])


def probe(cli, cmd: str) -> str:
    """现有授权执行接口；调用方需先 shlex.quote 所有外部参数。"""
    if cli is None:
        raise ValueError("原库回验需要已连接的压测机只读 SSH 会话")
    i, o, e = sudo_exec(cli, "sudo -n bash -c " + shlex.quote(cmd), timeout=45)
    out, err = o.read(), e.read()
    if o.channel.recv_exit_status() != 0:
        raise RuntimeError(f"只读远端核验失败: {err.decode('utf-8', 'replace')[:500]}")
    return out.decode("utf-8", "replace")


def model_scope(sid: str) -> str | None:
    parts = str(sid).split("-")
    return parts[1] if len(parts) >= 2 and parts[1] in MODEL_GROUP else None



RECOVERY_PATTERN = r"(?:__token_v(?:1|2)_)?"


def is_recovered_name(name: str) -> bool:
    return PurePosixPath(name).name.startswith(("__token_v1_", "__token_v2_"))


def recovered_read_candidate(target: PurePosixPath) -> PurePosixPath:
    for prefix in ("__token_v2_", "__token_v1_"):
        candidate = target.parent / (prefix + target.name)
        if candidate.as_posix() == target.as_posix():
            return candidate
    return target.parent / ("__token_v2_" + target.name)


def result_concurrency(name: str) -> int:
    match = re.fullmatch(RECOVERY_PATTERN + r"(?:agent_)?c(\d+)(?:\.k\d+)?\.json", PurePosixPath(name).name)
    if not match:
        raise ValueError(f"非档位结果文件名: {name}")
    return int(match[1])


def split_probe(raw: str) -> tuple[list[str], list[str]]:
    """把结果枚举和进程输出分开；不让标记行进入 Path 解析。"""
    try:
        paths, procs = raw.split(f"\n{SENTINEL}\n", 1)
    except ValueError as exc:
        raise RuntimeError("远端只读查询缺少进程分隔标记") from exc
    return ([line.strip() for line in paths.splitlines() if line.strip()],
            [line.strip() for line in procs.splitlines() if line.strip()])


def process_matches(line: str) -> bool:
    """固定脚本名及参数；不接受 pgrep 的 SSH/bash -c 自身命令行。"""
    parts = line.strip().split(None, 1)
    if len(parts) != 2 or not parts[0].isdigit():
        return False
    command = parts[1]
    return re.fullmatch(
        r"(?:/bin/)?bash (?:/root/perftest/all_v2/bin/|\./)?limit_break_run\.sh (?:DS|KIMI|KIMI_PRO)",
        command) is not None


def sanitizer(plan: dict) -> dict:
    """镜像只留非敏感计划字段，生产凭据不进入工作区输出或日志。"""
    sensitive = {"api_key", "api_keys", "api_keys_all"}
    return {key: value for key, value in plan.items() if key not in sensitive and key != "notes"}


def sid_group(sid: str) -> str | None:
    parts = sid.split("-")
    if len(parts) >= 3 and parts[0] == "S" and parts[1] in MODEL_GROUP and parts[2].startswith("WATER_"):
        return MODEL_GROUP[parts[1]]
    return None


def recovered_source_name(name: str) -> tuple[PurePosixPath, list[PurePosixPath]]:
    """保留可推导的来源候选；聚合恢复件还必须读取 raw_result_files。"""
    rel = PurePosixPath(name)
    from repair_token_evidence import strip_recovery_prefix
    basename, prefix = strip_recovery_prefix(rel.name)
    if prefix is None:
        return rel, [rel]
    bare = rel.with_name(basename)
    if bare.name.endswith(".k0.json"):
        raise ValueError("派生恢复结果必须使用 canonical c{n}.json 名，不冒充 .k0 原件")
    return bare, [bare, bare.with_name(bare.stem + ".k0.json")]


def select_result_paths(names: list[str]) -> list[PurePosixPath]:
    """每件结果至多入账一次；完整聚合和恢复件优先于原始 worker 分片。

    原始分片不单独呈现：既可能是同 worker 的 .k0，也可能是真多 key 的
    一部分。只有恢复件的 raw_result_files / 分片 SHA 能证明它是完整聚合。
    """
    paths = {PurePosixPath(name) for name in names}
    by_tier: dict[PurePosixPath, list[PurePosixPath]] = {}
    for rel in paths:
        if len(rel.parts) != 2 or sid_group(rel.parts[0]) is None:
            continue
        match = re.fullmatch(RECOVERY_PATTERN + r"(?:agent_)?c\d+(?:\.k\d+)?\.json", rel.name)
        if not match or re.match(r"__token_v(?:1|2)_agent_", rel.name):
            continue
        basename = re.sub(r"^__token_v(?:1|2)_", "", rel.name)
        key = rel.parent / (basename.split(".k", 1)[0].removesuffix(".json") + ".json")
        by_tier.setdefault(key, []).append(rel)
    missing = [key for key, sources in by_tier.items()
               if all(re.search(r"\.k\d+\.json$", rel.name) for rel in sources)]
    if missing:
        raise ValueError("缺少完整聚合/Token 恢复件，原始分片不独立入账: "
                        + ", ".join(str(by_tier[key][0]) for key in sorted(missing)))
    return sorted(by_tier, key=lambda p: (p.parts[0], "agent_" in p.name,
                                           result_concurrency(p.name)))


def result_selection_errors(names: list[str]) -> list[str]:
    """逐档报告不完整来源；报告不会让原始 .kN 变成验收档。"""
    try:
        select_result_paths(names)
    except ValueError as exc:
        marker = "缺少完整聚合/Token 恢复件，原始分片不独立入账: "
        return str(exc).split(marker, 1)[1].split(", ") if marker in str(exc) else [str(exc)]
    return []


def original_source_names(rel: PurePosixPath, result: dict) -> list[str]:
    """恢复件登记的所有原始文件必须保留，不能仅核验 k0。"""
    names = result.get("raw_result_files")
    if ((not names or len(names) < 2)
            and ((result.get("multi_key") or {}).get("total_shards", 1) > 1
                 or (result.get("token_recovery") or {}).get("source")
                 == "closed_actual_source_results_and_consistent_sqlite")):
        raise ValueError("聚合结果的原始分片清单不完整，禁止猜测来源")
    if names is not None:
        provenance = result.get("token_recovery") or {}
        aggregate = bool(((result.get("multi_key") or {}).get("total_shards") or 1) > 1)
        if aggregate and provenance.get("source") not in (
                "closed_actual_source_results_and_consistent_sqlite",
                "closed_mapped_canonical_evidence_v1"):
            raise RuntimeError("多 worker 聚合未经原分片与 SHA 核验")
        minimum = 2 if aggregate else 1
        if len(names) < minimum or len(set(names)) != len(names):
            raise ValueError("恢复件的原始分片清单不完整或重复")
        return names
    provenance = result.get("token_recovery") or {}
    if provenance.get("source") == "closed_actual_source_results_and_consistent_sqlite":
        raise ValueError("聚合恢复件缺失全部原始分片清单")
    direct, _ = recovered_source_name(rel.as_posix())
    return [name.name for name in (direct, direct.with_name(direct.stem + ".k0.json"))]


def canonical_result_path(plan: dict, conc: int, tier: Path) -> Path:
    """只用于本地镜像映射，不能据此复制或修改远端原始文件。"""
    from repair_token_evidence import original_and_recovery
    direct, recovered = original_and_recovery(plan, conc)
    return recovered if is_recovered_name(tier.name) else direct


def canonical_result_concurrency(name: str) -> int:
    return result_concurrency(PurePosixPath(name).name)


def plan_for_result(sid: str, conc: int, raw: str) -> tuple[dict, dict]:
    """将远端计划与逐档结果一起读取；避免拿 K3 计划误校验 K3.1-Pro。"""
    group = sid_group(sid)
    if group is None:
        raise ValueError(f"非本轮三模型 SID: {sid}")
    try:
        plan, result = raw.split("\n__RESULT__\n", 1)
        return json.loads(plan), json.loads(result)
    except (ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"远端计划/结果 JSON 损坏 {sid} c{conc}: {exc}") from exc


def c_probe_optional(cli, remote: str) -> str | None:
    """不存在（ENOENT）是未启动；其他权限问题必须保留错误提示。"""
    cmd = f"if test -f {shlex.quote(remote)}; then cat -- {shlex.quote(remote)}; else echo __NOT_STARTED__; fi"
    raw = probe(cli, cmd)
    return None if raw.strip() == "__NOT_STARTED__" else raw


def read_file(cli, local: Path, remote: str) -> None:
    raw = probe(cli, f"tail -c +1 -- {shlex.quote(remote)} | base64 -w0")
    local.parent.mkdir(parents=True, exist_ok=True)
    try:
        lines = raw.splitlines()
        start = next(i for i, line in enumerate(lines)
                     if line.strip() and not line.lstrip().startswith("{"))
        encoded = "".join(lines[start:])
        local.write_bytes(base64.b64decode(encoded, validate=True))
    except (StopIteration, ValueError) as exc:
        raise RuntimeError(f"远端 base64 证据无效 {remote}") from exc


def load_remote_tier(cli, sid: str, conc: int, rel: PurePosixPath) -> tuple[dict, dict, dict]:
    group = sid_group(sid)
    if group is None:
        raise ValueError(f"非本轮三模型 SID: {sid}")
    plan_path = f"/root/perftest/all_v2/plans/{group}/{sid}.json"
    tier_path = f"{REMOTE_ROOT}/{rel.as_posix()}"
    raw = probe(cli, f"cat -- {shlex.quote(plan_path)}; printf '\\n__RESULT__\\n'; cat -- {shlex.quote(tier_path)}")
    plan, result = plan_for_result(sid, conc, raw)
    if result.get("concurrency_contract") != vt.result_contract(plan):
        raise ValueError(f"{sid} c{conc}: 与计划不匹配的统计合同，保留远端证据但不纳入本轮")
    if result["sid"] != plan["sid"] or int(result["concurrency"]) != conc:
        raise ValueError(f"{sid} c{conc}: 计划/结果 SID 或并发不一致")
    return plan, result, validate_local(plan, result)


def validate_local(plan: dict, result: dict) -> list[str]:
    """纯校验入口，样本量提示存于采集索引，不重复刷屏。"""
    with contextlib.redirect_stdout(io.StringIO()):
        return vt.validate(plan, result)


def token_summary(steady: dict) -> dict:
    """原始总量 / 窗口重算速率；缺字段显式为 None，不以 0 代表缺失。"""
    window = steady.get("window_s")

    def rate(total_key: str, canonical_key: str | None = None) -> float | None:
        total = steady.get(total_key)
        canonical = steady.get(canonical_key) if canonical_key else None
        return canonical if canonical is not None else (
            round(total / window, 2) if isinstance(total, (int, float)) and window else None)

    success = steady.get("success") or 0
    tasks = steady.get("sessions_completed") or 0
    return {
        "in_tok_total": steady.get("in_tok_total"),
        "out_tok_total": steady.get("out_tok_total"),
        "total_tok": ((steady.get("in_tok_total") or 0) + (steady.get("out_tok_total") or 0)
                      if steady.get("in_tok_total") is not None and steady.get("out_tok_total") is not None else None),
        "cached_tok_total": steady.get("cached_tok_total"),
        "avg_in_tokens": steady.get("avg_in_tokens", steady.get("avg_in_tok")),
        "avg_out_tokens": steady.get("avg_out_tokens", steady.get("avg_out_tok")),
        "input_tok_s": rate("in_tok_total", "in_tok_per_s"),
        "output_tok_s": rate("out_tok_total", "out_tok_per_s"),
        "total_tok_s": (steady.get("total_tok_per_s")
                          if steady.get("total_tok_per_s") is not None else steady.get("total_tok_s")
                          if steady.get("total_tok_s") is not None else
                          round((steady["in_tok_total"] + steady["out_tok_total"]) / window, 2)
                          if steady.get("in_tok_total") is not None and steady.get("out_tok_total") is not None and window else None),
        "usage_observed_success": steady.get("usage_observed_success"),
        "usage_missing_success": steady.get("usage_missing_success"),
        "cache_usage_observed": steady.get("cache_usage_observed"),
        "cache_hit_pct": steady.get("kv_cache_hit_pct"),
        "goodput_output_tok_s": steady.get("goodput_output_tok_s"),
        "goodput_input_tok_s": steady.get("goodput_input_tok_s"),
        "goodput_total_tok_s": steady.get("goodput_total_tok_s"),
        "sessions_completed": steady.get("sessions_completed"),
        "successful_tasks_per_min": steady.get("successful_tasks_per_min"),
        "goodput_tasks": steady.get("goodput_tasks"),
        "goodput_tasks_per_min": steady.get("goodput_tasks_per_min"),
        "task_in_tok_total": steady.get("session_in_tok_total"),
        "task_out_tok_total": steady.get("session_out_tok_total"),
        "task_cached_tok_total": steady.get("session_cached_tok_total"),
        "avg_in_tok_per_completed_task": steady.get("avg_in_tok_per_completed_task"),
        "avg_out_tok_per_completed_task": steady.get("avg_out_tok_per_completed_task"),
        "goodput_task_in_tok_total": steady.get("goodput_task_in_tok_total"),
        "goodput_task_out_tok_total": steady.get("goodput_task_out_tok_total"),
        "sample_sufficient_for_C_star": success >= 3000,
        "task_sample_sufficient": tasks >= 3000 if steady.get("sessions_completed") is not None else None,
    }


def capture_monitor(sid: str, steady: dict) -> tuple[dict | None, str | None]:
    """Grafana 仅在内网本地访问，证据无效时不影响队列，更不把空值写成零。"""
    if not Path(g.CRED_FILE).is_file():
        return None, f"本地 Grafana 凭据不可读: {g.CRED_FILE}"
    try:
        monitor = g.capture_tier_window(sid, steady["t_steady_start"], steady["t_steady_end"])
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if not isinstance(monitor, dict):
        return monitor, "Grafana 登录、凭据或模型标签无效"
    errors = list(monitor.pop("query_errors", []) or [])
    gpu = monitor.get("gpu") or {}
    if gpu.get("error"):
        errors.append(f"gpu: {gpu['error']}")
    if not all(monitor.get("series", {}).get(name) for name in ("run_reqs", "kv_usage")):
        errors.append("缺少 run_reqs 或 kv_usage 原始序列，不作资源墙证据")
    return monitor, "; ".join(errors) or None


def verify_recovery_sources(cli, plan: dict, sid: str, paths: list[str],
                            selected: PurePosixPath, result: dict) -> None:
    """返回前逐一回读所有原始来源，SHA 或来源身份任一不符即拒绝。"""
    if not result.get("token_recovery"):
        return
    from repair_token_evidence import CLOSED_DATASET_SOURCE
    if (result["token_recovery"].get("source") == CLOSED_DATASET_SOURCE
            and is_recovered_name(selected.name)):
        # This source is a derived receipt, not fabricated original-completion JSON.
        monitor = result.get("steady") or {}
        if (monitor.get("time_origin") != "runner_dispatch_log_aligned_to_sqlite_min_start"
                or not (result["token_recovery"].get("dispatch") or {}).get("queue_progress_log")):
            raise ValueError("闭合原库恢复缺原始墙钟证明；保留原时间轴，但不送事后 Grafana 映射")
        # A full source-side SHA/SQLite replay remains mandatory. Lightweight
        # identity/contract checks here never replace this remote final receipt.
        command = (
            "/root/perftest/venv-evalscope/bin/python -c " + shlex.quote(
                "import json,sys;from pathlib import Path;sys.path.insert(0,"
                "'/root/perftest/all_v2/bin');import repair_token_evidence as r;"
                "p=json.loads(Path(sys.argv[1]).read_text());"
                "ok,out=r.validate_recovered(p,Path(sys.argv[2]));"
                "assert ok,'原 SQLite SHA 及双窗重放失败'")
            + " " + shlex.quote(f"/root/perftest/all_v2/plans/{MODEL_GROUP[sid.split('-')[1]]}/{sid}.json")
            + " " + shlex.quote(f"{REMOTE_ROOT}/{sid}/{selected.name}"))
        verify = json.loads(probe(cli, command))
        if verify != {"valid": True, "sid": sid,
                      "concurrency": int(result["concurrency"])}:
            raise ValueError("闭合原库原机回读的 SID/并发或完整性不一致")
        return
    import hashlib
    import repair_token_evidence as repair
    provenance = result["token_recovery"]
    aggregate = provenance.get("source") == "closed_actual_source_results_and_consistent_sqlite"
    if aggregate and is_recovered_name(selected.name):
        raise ValueError("多分片恢复件必须使用 canonical c{n}.json 文件名")
    sources = provenance.get("raw_evidence", {}).get("sources") or []
    if aggregate and len(sources) < 2:
        raise ValueError("聚合恢复件必须有至少两个实际原始分片")
    names = original_source_names(selected, result)
    if aggregate and (len(sources) < 2 or len(sources) != len(names)
                      or set(names) != {source.get("result_file") for source in sources}):
        raise ValueError("聚合恢复件缺少完整且唯一的原始分片清单")
    expected_by_name = {source.get("result_file"): source.get("result_sha256") for source in sources}
    if not aggregate:
        existing = [name for name in names if f"{REMOTE_ROOT}/{sid}/{name}" in paths]
        if not existing:
            raise ValueError(f"{sid}: 恢复结果的原始 .k0/canonical 来源未保留，拒绝计入")
        if len(existing) > 1:
            raise ValueError(f"{sid}: 恢复结果原始 canonical 与 .k0 同时存在，拒绝猜测来源: {existing}")
        # 单 worker 可能保留 c{n}.k0 或旧 c{n}.json；按实际保留件选择 SHA 来源。
        # 多 worker 的每个原始分片都必须逐项核对，不能复用本分支。
        expected_by_name = {existing[0]: provenance.get("original_result_sha256")}
    for name, expected_sha in expected_by_name.items():
        if not name or PurePosixPath(name).name != name:
            raise ValueError("原始分片登记含越界路径")
        original_remote = f"{REMOTE_ROOT}/{sid}/{name}"
        if original_remote not in paths:
            raise ValueError(f"恢复结果的原始分片未保留: {name}")
        raw_original = probe(cli, "cat -- " + shlex.quote(original_remote))
        original_result = json.loads(raw_original)
        repair._identity(plan, original_result)
        if not expected_sha or hashlib.sha256(raw_original.encode("utf-8")).hexdigest() != expected_sha:
            raise ValueError(f"恢复结果与原 JSON SHA 不匹配: {name}")
        if not aggregate:
            return
    if not aggregate:
        raise ValueError(f"{sid}: 恢复结果的原始 .k0/canonical 来源未保留，拒绝计入")


def collect(args) -> dict:
    if args.out is None:
        args.out = WORKSPACE / "output" / "three-models-limit-20261117"
    for child in ("results", "monitoring"):
        (args.out / child).mkdir(parents=True, exist_ok=True)
    cli = ssh_client()
    with tempfile.TemporaryDirectory(prefix="limit_plans_") as temp:
        temp_dir = Path(temp)
        try:
            records, record_errors = [], []
            cmd = (
                f"find {shlex.quote(REMOTE_ROOT)} -maxdepth 2 -type f "
                r"-regextype posix-extended -regex '.*/(__token_v(1|2)_)?(agent_)?c[0-9]+(\.k[0-9]+)?\.json' -print; "
                f"printf '\\n{SENTINEL}\\n'; "
                "pgrep -af 'limit_break_run.sh (DS|KIMI|KIMI_PRO)$' || true"
            )
            paths, procs = split_probe(probe(cli, cmd))
            relatives = [PurePosixPath(name).relative_to(REMOTE_ROOT).as_posix() for name in paths]
            selected = []
            for missing in result_selection_errors(relatives):
                missing_rel = PurePosixPath(missing)
                record_errors.append({"source": missing,
                                      "errors": ["缺少完整聚合/Token 恢复件，原始分片不独立入账"]})
                print(json.dumps(record_errors[-1], ensure_ascii=False), flush=True)
            selected = select_result_paths([
                rel for rel in relatives if rel not in result_selection_errors(relatives)])
            relative_set = set(relatives)
            for target_rel in selected:
                bare_rel = target_rel
                sid = target_rel.parts[0]
                try:
                    read_rel = target_rel
                    recovery_rel = next((target_rel.parent / (prefix + target_rel.name)
                                         for prefix in ("__token_v2_", "__token_v1_")
                                         if (target_rel.parent / (prefix + target_rel.name)).as_posix()
                                         in relative_set), None)
                    if target_rel.as_posix() not in relative_set and recovery_rel is not None:
                        read_rel = recovery_rel
                    target = args.out / "results" / Path(*bare_rel.parts)
                    plan, result, errors = load_remote_tier(
                        cli, sid, result_concurrency(target_rel.name), read_rel)
                    verify_recovery_sources(cli, plan, sid, paths, read_rel, result)
                    if errors:
                        record_errors.append({"sid": sid, "concurrency": result.get("concurrency"),
                                              "source": str(read_rel), "errors": errors})
                        print(json.dumps(record_errors[-1], ensure_ascii=False), flush=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
                    plan_target = target.parent / "plan.json"
                    plan_target.write_text(json.dumps(sanitizer(plan), ensure_ascii=False, indent=1), encoding="utf-8")
                    steady = result["steady"]
                    monitor, monitor_error = capture_monitor(sid, steady)
                    if monitor is not None:
                        (args.out / "monitoring" / f"{sid}_{target.stem}.json").write_text(
                            json.dumps({"sid": sid, "concurrency": result["concurrency"],
                                        "window": {"start": steady["t_steady_start"], "end": steady["t_steady_end"]},
                                        "evidence": monitor}, ensure_ascii=False, indent=1), encoding="utf-8")
                    records.append({"sid": sid, "concurrency": result["concurrency"],
                                    "window_s": steady.get("window_s"),
                                    "requests": steady.get("requests"), "success": steady.get("success"),
                                    **token_summary(steady),
                                    "monitor_captured": monitor is not None,
                                    "monitor_error": monitor_error})
                    print(json.dumps(records[-1], ensure_ascii=False), flush=True)
                except Exception as exc:
                    record_errors.append({"source": str(target_rel), "errors": [f"{type(exc).__name__}: {exc}"]})
                    print(json.dumps(record_errors[-1], ensure_ascii=False), flush=True)
            state = {}
            for scope in MODEL_GROUP:
                status_raw = c_probe_optional(cli, f"{REMOTE_ROOT}/_queue_status_{scope}.json")
                state[scope] = (json.loads(status_raw) if status_raw is not None else
                                {"status": "not_started"})
            snapshot = {"collected_at": time.strftime("%F %T %z"), "validated_tiers": records,
                        "record_errors": record_errors,
                        "queue_running": any(process_matches(line) for line in procs),
                        "queue_processes": procs,
                        "queue_status": state,
                        "evidence_scope": "complete_json_validation_and_monitor_capture; not final C_star",
                        "raw_sqlite": "retained_remote_do_not_snapshot_while_writer_active"}
            (args.out / "collection_index.json").write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
            for rel in selected:
                if rel.as_posix() in paths:
                    continue
                # 旧 recovery _SHA 失配时保留对上一轮 canonical 镜像的显式失败记录，
                # 不能仅因派生件被排除就当作从未采集过这一档。
                print(json.dumps({"pending_source_validation": rel.as_posix()}, ensure_ascii=False))
            print(json.dumps({"collected_validated_tiers": len(records),
                              "record_error_count": len(record_errors),
                              "queue_running": snapshot["queue_running"],
                              "queue_status": state}, ensure_ascii=False))
            return snapshot
        finally:
            cli.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    collect(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
