#!/usr/bin/env python3
"""队列档间衔接：原始证据已完整才恢复/升档；不按执行时长杀死压力进程。"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import repair_token_evidence as repair
import validate_tier


def source_result(plan: dict, conc: int, root: Path) -> tuple[Path, dict] | None:
    tier = root / plan["sid"]
    if plan.get("runner") != "agent" and (tier / f"c{conc}.json").is_file() and (tier / f"c{conc}.k0.json").is_file():
        raise RuntimeError("canonical 与旧 .k0 同时存在，必须人工厘清来源")
    names = ([f"agent_c{conc}.json"] if plan.get("runner") == "agent"
             else [f"c{conc}.json", f"c{conc}.k0.json"])
    for name in names:
        path = tier / name
        if not path.is_file():
            continue
        result = json.loads(path.read_text(encoding="utf-8"))
        repair._identity(plan, result)
        if int(result.get("concurrency", -1)) != conc:
            raise RuntimeError("结果并发与目标档不一致")
        return path, result
    return None


def discover(plan: dict, conc: int, root: Path) -> list[Path]:
    tier = root / plan["sid"]
    registry = tier / f"c{conc}.dispatch.json"
    if registry.is_file():
        data = json.loads(registry.read_text(encoding="utf-8"))
        if data.get("sid") != plan["sid"] or int(data.get("concurrency", -1)) != conc:
            raise RuntimeError("执行登记 SID 或并发不匹配")
        if data.get("concurrency_parts") == [1] * conc:
            if plan.get("runner") == "agent":
                raise RuntimeError("Agent 登记不符合数据集分片恢复合同")
            tier_matches = list(tier.glob("evalscope/*/parallel_*/benchmark_data.db"))
            single_path = tier / f"c{conc}.k0.json"
            source_dir = tier / "evalscope" / f"{plan['sid']}-c{conc}.k0"
            expected = list(source_dir.glob("parallel_*/benchmark_data.db"))
            if (single_path.is_file() and len(tier_matches) == 1
                    and len(expected) == 1 and expected == tier_matches):
                repair._identity(plan, json.loads(single_path.read_text(encoding="utf-8")))
                return [single_path]
            if source_dir.exists() or single_path.is_file():
                raise RuntimeError("单 worker 登记与真实结果/SQLite 映射不一致")
            return []
        if data.get("concurrency_parts") == [conc]:
            single_path = tier / f"c{conc}.k0.json"
            if single_path.is_file():
                repair._identity(plan, json.loads(single_path.read_text(encoding="utf-8")))
                return [single_path]
            return []
        if data.get("TIER_KEY_IDX_mode") != "subprocess_env_exact_index":
            raise RuntimeError("执行登记不是可核验的实际分片映射")
        parts = data.get("concurrency_parts")
        if (not isinstance(parts, list) or len(parts) < 2
                or any(type(pc) is not int or pc < 1 for pc in parts)
                or sum(parts) != conc):
            raise RuntimeError("执行登记的分片映射不完整")
        paths = []
        for index, shard_conc in enumerate(parts):
            path = tier / f"c{shard_conc}.k{index}.json"
            if not path.is_file():
                raise RuntimeError(f"登记分片尚未完整产出: {path.name}")
            result = json.loads(path.read_text(encoding="utf-8"))
            repair._identity(plan, result)
            if int(result.get("concurrency", -1)) != shard_conc:
                raise RuntimeError("登记分片与实际结果并发不一致")
            paths.append(path)
        return paths
    # 无执行登记的单 worker 结果继续走独立恢复，不能把同档的其他库猜作分片。
    return []


def discover_from_result(plan: dict, conc: int, root: Path, aggregate: dict) -> list[Path]:
    """完整聚合自带精确分片映射时，核验清单而非要求外层登记永存。"""
    multi = aggregate.get("multi_key") or {}
    parts = multi.get("concurrency_parts")
    names = aggregate.get("raw_result_files")
    if (not isinstance(parts, list) or not isinstance(names, list)
            or len(parts) < 2 or len(parts) != len(names) or sum(parts) != conc
            or any(type(pc) is not int or pc < 1 for pc in parts)):
        raise RuntimeError("canonical 的实际分片映射不完整，禁止猜测恢复")
    paths = []
    for index, (shard_conc, name) in enumerate(zip(parts, names)):
        expected = f"c{shard_conc}.k{index}.json"
        if name != expected:
            raise RuntimeError("canonical 的分片路径和真实索引不一致")
        path = root / plan["sid"] / name
        if not path.is_file():
            raise RuntimeError(f"canonical 的原始分片缺失: {name}")
        result = json.loads(path.read_text(encoding="utf-8"))
        repair._identity(plan, result)
        if int(result.get("concurrency", -1)) != shard_conc:
            raise RuntimeError("canonical 的分片并发不一致")
        paths.append(path)
    return paths


def mapped_canonical_receipt(original_path: Path, original: dict,
                             source_paths: list[Path]) -> dict:
    """完整 canonical 只增加独立来源证明；不改原件或运行指标。"""
    import copy
    rebuilt = copy.deepcopy(original)
    rebuilt["token_recovery"] = {
        "version": "token_v1", "source": "closed_mapped_canonical_evidence_v1",
        "original_preserved": True, "original_result_sha256": repair.sha256(original_path),
        "raw_evidence": {"sources": [
            {"result_file": path.name, "result_sha256": repair.sha256(path)}
            for path in source_paths]},
    }
    rebuilt.update(repair.execution_identity(plan))
    return rebuilt


def emit_valid(source: str, result: dict, write: bool) -> None:
    steady = result["steady"]
    print(json.dumps({
        "valid": True, "source": source, "write": write,
        "requests": steady["requests"], "success": steady["success"],
        "in_tok_total": steady["in_tok_total"], "out_tok_total": steady["out_tok_total"],
        "cached_tok_total": steady["cached_tok_total"],
        "in_tok_per_s": steady["in_tok_per_s"], "out_tok_per_s": steady["out_tok_per_s"],
        "total_tok_s": steady["total_tok_per_s"]}, ensure_ascii=False))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("plan", type=Path)
    ap.add_argument("concurrency", type=int)
    ap.add_argument("root", type=Path)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--replacement-run", action="store_true",
                    help="仅计划已核验的归档替代档；旧原档不得借此绕过完整性校验")
    ap.add_argument("--verify-incomplete", action="store_true")
    ap.add_argument("--after-stop", action="store_true")
    ap.add_argument("--dispatch-proof", type=Path,
                    help="闭合原库的原始队列/执行日志 SHA 绑定证明；仅在无正常结果 JSON 时使用")
    ap.add_argument("--allow-missing-cache", action="store_true",
                    help="仅允许输入/输出 usage 完整但原始缓存明细全缺的旧档；warm 前提仍未知")
    args = ap.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    root = args.root.resolve()
    if (root / plan["sid"]).resolve() != Path(plan["outputs_dir"]).resolve() / plan["sid"]:
        raise RuntimeError("结果根/计划输出目录不一致，禁止跨模型获取")
    rerun = plan.get("rerun_evidence")
    if rerun is not None:
        # 授权即使附带了不存在的清单，也仍然是替代执行声明。任何身份、
        # 固定窗、路径或 SHA 失配都必须拒绝，不能退化成无证据空档。
        if plan.get("form") != "dataset" or plan.get("runner") != "sweep" or not plan.get("run_id"):
            raise RuntimeError("归档替代授权仅用于真实 run_id 绑定的数据集档")
        required = ("authorized_by_user", "scope", "authorized_target_sid",
                    "authorized_concurrency", "authorized_dataset",
                    "authorization_scope", "prior_sqlite_archived_verified",
                    "manifest", "duration")
        if (not isinstance(rerun, dict) or any(key not in rerun for key in required)
                or rerun.get("authorized_by_user") is not True
                or rerun.get("scope") != "this_exact_tier_only"
                or rerun.get("authorization_scope") != "this_exact_tier_only"
                or rerun.get("authorized_target_sid") != plan["sid"]
                or rerun.get("authorized_dataset") != plan["sid"]
                or int(rerun["authorized_concurrency"]) != args.concurrency
                or int(rerun["duration"]) != 1980
                or int(plan.get("duration", -1)) != 1980
                or int(plan.get("discard_s", -1)) != 180
                or int(plan.get("measure_s", -1)) != 1800
                or rerun.get("prior_sqlite_archived_verified") is not True):
            raise RuntimeError("替代档的 SID、并发、授权或固定窗不匹配，禁止重跑")
        manifest_rel = str(rerun.get("manifest") or "")
        manifest = ((root / manifest_rel)
                    if manifest_rel.startswith("evidence_archive/")
                    and ".." not in Path(manifest_rel).parts else None)
        if manifest is None or not manifest.is_file():
            raise RuntimeError("替代档缺已归档原库清单，禁止作为空档启动")
        from archive_interrupted_exact_tier import validate_archive
        if not validate_archive(manifest, expected_sid=plan["sid"],
                                expected_conc=args.concurrency):
            raise RuntimeError("替代档的原档归档身份失配")
        # 清单本身先验 SHA 再回读，且字段必须与真实清单相同。授权人不能
        # 用同目录下另一份归档或手工修改名字来替代精确的原档认可。
        stored_manifest = json.loads(manifest.read_text(encoding="utf-8"))
        if rerun.get("manifest_sha256") != repair.sha256(manifest):
            raise RuntimeError("替代档授权未绑定实际归档清单 SHA")
        if (rerun.get("manifest_path") != manifest_rel
                or rerun.get("archive_artifact_sha256") != repair.sha256(manifest)
                or rerun.get("manifest_sid") != stored_manifest["sid"]
                or rerun.get("manifest_concurrency") != stored_manifest["concurrency"]
                or rerun.get("manifest_queue_returncode") != stored_manifest["queue_returncode"]):
            raise RuntimeError("替代档授权与清单路径、SHA 或异常身份不一致")
    if args.after_stop and args.write:
        raise RuntimeError("异常退出后先 dry-run 核验；不可直接写入恢复证据")
    # 未通过完整 SHA/身份归档核验，一律不把异常残骸当成可覆盖的新档。
    direct, recovered = repair.original_and_recovery(plan, args.concurrency)
    if args.replacement_run:
        if plan.get("rerun_evidence") is None:
            raise RuntimeError("--replacement-run 只能用于有完整归档授权的计划")
        rerun = plan.get("rerun_evidence") or {}
        manifest_path = root / str(rerun.get("manifest", ""))
        if plan.get("form") != "dataset" or not plan.get("run_id") or not manifest_path.is_file():
            raise RuntimeError("替代档恢复不得用于不精确的证据来源")
        from archive_interrupted_exact_tier import validate_archive
        if not validate_archive(manifest_path, expected_sid=plan["sid"],
                                expected_conc=args.concurrency):
            raise RuntimeError("替代档的原档归档身份失配")
    source = source_result(plan, args.concurrency, root)

    if args.verify_incomplete:
        # 任何登记、结果、执行目录或审计目录都不是“真正空缺”。
        # 即使来源 schema 异常而无法解释，也不能作为新档覆盖。
        registry_exists = (root / plan["sid"] / f"c{args.concurrency}.dispatch.json").is_file()
        rerun_registry = root / plan["sid"] / f"c{args.concurrency}.dispatch_rerun.json"
        registry_exists = registry_exists or rerun_registry.is_file()
        repair._worker_layout_guard(root / plan["sid"], plan["sid"], args.concurrency)
        source_dirs = sorted(str(path.relative_to(root)) for path in
                             (root / plan["sid"] / "evalscope").glob(
                                 f"{plan['sid']}-c{args.concurrency}.k*"))
        audit_dirs = sorted(str(path.relative_to(root)) for path in
                            (root / plan["sid"] / "audit").glob(
                                f"agent_c{args.concurrency}*"))
        evidence_files = sorted(
            str(path.relative_to(root)) for path in (root / plan["sid"]).glob(
                f"*c{args.concurrency}*.json"))
        worker_dir, _ = repair._worker_layout(root / plan["sid"], plan["sid"], args.concurrency)
        if worker_dir.exists():
            source_dirs.append(str(worker_dir.relative_to(root)))
        if direct.is_file():
            evidence_files.append(str(direct.relative_to(root)))
        if recovered.is_file():
            evidence_files.append(str(recovered.relative_to(root)))
        existing_evidence = sorted(set(evidence_files + source_dirs + audit_dirs))
        rerun = plan.get("rerun_evidence") or {}
        manifest_rel = str(rerun.get("manifest") or "")
        manifest = ((root / manifest_rel) if manifest_rel.startswith("evidence_archive/")
                    and ".." not in Path(manifest_rel).parts else None)
        archive_ok = False
        if manifest is not None and manifest.is_file():
            try:
                import archive_interrupted_exact_tier as archive
                archive_ok = archive.validate_archive(
                    manifest, expected_sid=plan["sid"], expected_conc=args.concurrency)
                required = ("authorized_by_user", "scope", "authorized_target_sid",
                            "authorized_concurrency", "authorized_dataset",
                            "authorization_scope", "prior_sqlite_archived_verified",
                            "manifest", "duration")
                if any(key not in rerun for key in required):
                    raise RuntimeError("本档重跑缺用户授权或完整固定窗锚点，禁止猜测继承")
                archive_ok = (archive_ok and rerun.get("authorized_by_user") is True
                              and rerun.get("scope") == "this_exact_tier_only"
                              and rerun.get("authorization_scope") == "this_exact_tier_only"
                              and rerun.get("authorized_target_sid") == plan["sid"]
                              and int(rerun["authorized_concurrency"]) == args.concurrency
                              and rerun.get("authorized_dataset") == plan["sid"]
                              and int(rerun["duration"]) == 1980
                              and int(plan["duration"]) == 1980
                              and int(plan["discard_s"]) == 180
                              and int(plan["measure_s"]) == 1800
                              and rerun.get("prior_sqlite_archived_verified") is True
                              and plan.get("form") == "dataset"
                              and plan.get("run_id"))
            except Exception as exc:
                print(json.dumps({"archive_rejected": str(exc)}, ensure_ascii=False))
                archive_ok = False
        if archive_ok:
            if source is not None or direct.is_file() or recovered.is_file() or registry_exists or existing_evidence:
                raise RuntimeError("归档完成后本档又出现执行证据；不得混用旧档/新档来源")
            print(json.dumps({"allow_new_run": True, "authorized_archived_rerun": True,
                              "sid": plan["sid"], "concurrency": args.concurrency,
                              "manifest": manifest_rel}, ensure_ascii=False))
            return 0
        if (source is not None or direct.is_file() or recovered.is_file()
                or registry_exists or existing_evidence):
            print(json.dumps({"allow_new_run": False, "recovery_required": True,
                              "sid": plan["sid"], "concurrency": args.concurrency,
                              "evidence": existing_evidence}, ensure_ascii=False))
            return 1
        print(json.dumps({"allow_new_run": True, "sid": plan["sid"],
                          "concurrency": args.concurrency}))
        return 0

    if (plan.get("form") == "dataset" and source is None
            and repair._worker_layout(
                root / plan["sid"], plan["sid"], args.concurrency)[0].exists()):
        dispatch = json.loads(args.dispatch_proof.read_text(encoding="utf-8")) if args.dispatch_proof else None
        rebuilt = repair.replay_closed_dataset_result(
            plan, args.concurrency, dispatch.get("t_start") if dispatch else None,
            dispatch=dispatch, allow_missing_cache=args.allow_missing_cache)
        source_name = "closed_dataset_original_sqlite"
        if rebuilt.get("cache_evidence_unavailable"):
            if not args.allow_missing_cache:
                raise RuntimeError("缓存全缺时必须显式允许 warm 前提未知")
            rebuilt["token_recovery"]["cache_evidence_waiver"] = (
                "raw_usage_columns_verified; raw_cache_observation_absent; warm_precondition_unknown")
        if not repair._valid_result(plan, rebuilt):
            raise RuntimeError("原库派生件完整性仍失败，禁止升档")
        if args.write:
            repair.atomic_json(recovered, rebuilt)
            ok, stored = repair.validate_recovered(plan, recovered)
            if not ok:
                raise RuntimeError("闭合原库派生件落盘后回读、SHA 或完整性校验失败")
            emit_valid(source_name, stored, True)
        else:
            emit_valid(source_name, rebuilt, False)
        return 0

    if plan.get("runner") == "agent":
        if recovered.is_file():
            raise RuntimeError("Agent 不使用数据集 Token 恢复件；应绑定原审计库验收")
        # 新档预检只需脱敏身份；只有存在的原库才恢复其 SLO 和计划指纹。
        if (source is not None or
                (root / plan["sid"] / "audit" / f"agent_c{args.concurrency}.db").is_file()):
            plan = repair.replay_plan_for_agent(plan, args.concurrency)
        if source is None:
            if not (root / plan["sid"] / "audit" / f"agent_c{args.concurrency}.db").is_file():
                raise RuntimeError("Agent 尚无原审计库；应先核验是否确实是未运行新档")
            # 未写结果不代表原库不存在；闭合的任务审计自身就是原始来源。
            # 不得走数据集 dispatch 分支，更不得靠覆盖重跑补齐摘要。
            result = repair.replay_closed_agent_result(plan, args.concurrency)
            if args.write:
                repair.atomic_json(direct, result)
                valid, stored = repair.validate_recovered(plan, direct)
                if not valid:
                    raise RuntimeError("Agent 原库派生结果落盘后的 SHA/审计复核失败")
                emit_valid("closed_agent_original_audit", stored, True)
            else:
                emit_valid("closed_agent_original_audit", result, False)
            return 0

    if source is not None and (source[1].get("multi_key") or {}).get("total_shards", 1) == 1:
        # 新执行器已保存完整双窗与 usage/cache 观测计数，直接复验原始 JSON。
        # 旧格式才进入兼容恢复；不为单字段格式兼容重复复制并重算整库。
        if repair._valid_result(plan, source[1], source[0]):
            emit_valid("already_valid", source[1], False)
            return 0
        valid, stored = repair.validate_recovered(plan, source[0])
        if valid:
            emit_valid("already_valid", stored, False)
            return 0

    if source is not None:
        source_path, original = source
        if (original.get("multi_key") or {}).get("concurrency_parts"):
            candidates = (discover(plan, args.concurrency, root)
                          or discover_from_result(plan, args.concurrency, root, original))
            if not candidates:
                raise RuntimeError("完整多 worker 档缺原始分片映射，必须保留现场核验")
            if source_path == direct and repair._valid_result(plan, original):
                rebuilt = mapped_canonical_receipt(source_path, original, candidates)
            else:
                rebuilt = repair.recover_sources(plan, args.concurrency, candidates)
            source_name = str(source_path)
        else:
            if direct.is_file() and source_path != direct:
                raise RuntimeError("canonical 与单 worker .k0 同时存在，拒绝猜测来源")
            rebuilt = repair.recover(plan, original, source_path,
                                     allow_missing_cache=args.allow_missing_cache)
            source_name = source_path.name
    else:
        candidates = discover(plan, args.concurrency, root)
        if not candidates:
            raise RuntimeError("该档尚无已登记完成结果；不是空结果代替完整证据的理由")
        if direct.is_file() or recovered.is_file():
            raise RuntimeError("分片与现有 canonical/恢复件同时存在，必须核验来源后决定是否入账")
        if len(candidates) == 1 and candidates[0].name == f"c{args.concurrency}.k0.json":
            original = json.loads(candidates[0].read_text(encoding="utf-8"))
            rebuilt = repair.recover(plan, original, candidates[0],
                                     allow_missing_cache=args.allow_missing_cache)
        else:
            rebuilt = repair.recover_sources(plan, args.concurrency, candidates)
        source_name = str(candidates[0])

    if not repair._valid_result(plan, rebuilt):
        raise RuntimeError("恢复后完整性仍失败，禁止升档")
    if rebuilt.get("cache_evidence_unavailable"):
        if not args.allow_missing_cache:
            raise RuntimeError("原始缓存明细整体缺失，必须显式允许缓存前提未知")
        rebuilt["token_recovery"]["cache_evidence_waiver"] = (
            "raw_usage_columns_verified; raw_cache_observation_absent; warm_precondition_unknown")
    if args.write:
        repair.atomic_json(recovered, rebuilt)
        ok, stored = repair.validate_recovered(plan, recovered)
        if not ok:
            raise RuntimeError("恢复写入后 SHA 或完整性回查失败")
        emit_valid(source_name, stored, True)
    else:
        emit_valid(source_name, rebuilt, False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
