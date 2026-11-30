"""Conservative cleanup of legacy generated performance scenarios.

prepare emits a review-only manifest. --backup preserves raw records/files. Only
--apply with that verified snapshot can remove the exact scoped DB rows and two
script kinds. Never removes perf_runs, raw reports or engine source files.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
from pathlib import Path, PurePosixPath

from sqlalchemy import select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.dataset import Dataset
from deeptutor.testlab_backend.models.perf_test import PerfRun, PerfScenario
from deeptutor.testlab_backend.services import perf_script
from deeptutor.testlab_backend.services.perf_domains import workspace_domain

ROOT = Path(__file__).resolve().parents[1]
BACKUPS = ROOT / "data/performance-cleanup-backups"


def serialize(model) -> dict:
    result = {}
    for column in model.__table__.columns:
        value = getattr(model, column.key)
        result[column.key] = value.isoformat() if hasattr(value, "isoformat") else value
        if isinstance(result[column.key], (list, dict)):
            continue
        elif result[column.key] is not None and not isinstance(result[column.key], (str, int, float, bool)):
            result[column.key] = str(result[column.key])
    return result


async def review(session) -> dict:
    scenarios = (await session.execute(select(PerfScenario))).scalars().all()
    legacy = [s for s in scenarios if not workspace_domain(s.script_path)]
    retained = [s for s in scenarios if workspace_domain(s.script_path)]
    referenced = {str((s.config or {}).get("dataset_id")) for s in retained}
    datasets = (await session.execute(
        select(Dataset).where(Dataset.module == "perf")
    )).scalars().all()
    removable = [d for d in datasets if str(d.id) not in referenced]
    active = (await session.execute(select(PerfRun.identifier).where(
        PerfRun.scenario_id.in_([s.id for s in legacy]), PerfRun.status.in_(["running", "pending"]),
    ))).scalars().all()
    if active:
        raise ValueError("存在活动旧压测运行，禁止删除")
    no_script = [s.identifier for s in legacy if not s.script_path]
    if no_script:
        raise ValueError(f"存在缺少脚本归属的旧场景，需人工复核：{no_script}")
    roots = {}
    for scenario in legacy:
        parts = PurePosixPath(str(scenario.script_path))
        root = perf_script.workspace_root().resolve()
        path = perf_script.script_abspath(scenario.script_path).resolve()
        if not path.is_relative_to(root) or len(parts.parts) != 3:
            raise ValueError(f"旧场景脚本路径不可信：{scenario.identifier}")
        for filename in ("perf_test.py", "locustfile.py", "dataset_prompts.txt"):
            artifact = path.parent / filename
            if artifact.is_file():
                roots[str(artifact)] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    return {
        "scenario_ids": [str(s.id) for s in legacy],
        "scenario_identifiers": [s.identifier for s in legacy],
        "dataset_ids": [str(d.id) for d in removable],
        "dataset_module": "perf",
        "files": roots,
        "preserved_scenarios": [s.identifier for s in retained],
        "preserved_dataset_ids": sorted(referenced),
        "dataset_count": len(removable),
        "ranges": {"root": str(perf_script.workspace_root()),
                   "scripts": list(dict.fromkeys(f"{s.identifier}/perf_test.py,locustfile.py" for s in legacy))},
    }


async def make_snapshot(session, backup_root: Path) -> dict:
    plan = await review(session)
    ids = [s for s in plan["scenario_ids"]]
    scenarios = (await session.execute(select(PerfScenario).where(PerfScenario.id.in_(ids)))).scalars().all()
    datasets = (await session.execute(select(Dataset).where(Dataset.module == "perf"))).scalars().all()
    runs = (await session.execute(select(PerfRun.id, PerfRun.scenario_id).where(
        PerfRun.scenario_id.in_([s.id for s in scenarios]),
    ))).all()
    data = {
        "scenario_rows": [serialize(row) for row in scenarios],
        "dataset_rows": [serialize(row) for row in datasets],
        "run_ids_by_scenario": {str(row.id): [str(item.id) for item in runs if item.scenario_id == row.id] for row in scenarios},
    }
    backup_root.mkdir(parents=True, exist_ok=False)
    database = backup_root / "database.json"
    database.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, digest in plan["files"].items():
        source = Path(name)
        relative = source.relative_to(perf_script.workspace_root())
        target = backup_root / "scripts" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError(f"备份校验失败：{relative}")
    manifest = plan | {
        "backup_data_sha256": hashlib.sha256(database.read_bytes()).hexdigest(),
        "backup_root": str(backup_root),
        "bundle_status": "verified",
    }
    (backup_root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


async def apply_snapshot(session, manifest: dict) -> dict:
    if manifest.get("bundle_status") != "verified":
        raise ValueError("备份未完成核验")
    current = await review(session)
    if (set(current["scenario_ids"]) != set(manifest["scenario_ids"])
            or set(current["dataset_ids"]) != set(manifest["dataset_ids"])
            or current["files"] != manifest["files"]):
        raise ValueError("当前旧场景或脚本已变化，必须重新生成清单并备份")
    scenarios = (await session.execute(select(PerfScenario).where(
        PerfScenario.id.in_(manifest["scenario_ids"])
    ).with_for_update())).scalars().all()
    if len(scenarios) != len(manifest["scenario_ids"]):
        raise ValueError("场景数量与备份范围不一致")
    datasets = (await session.execute(select(Dataset).where(
        Dataset.id.in_(manifest["dataset_ids"])
    ).with_for_update())).scalars().all()
    if len(datasets) != len(manifest["dataset_ids"]):
        raise ValueError("数据集数量与备份范围不一致")
    removed = []
    try:
        for name, expected in manifest["files"].items():
            artifact = Path(name)
            if hashlib.sha256(artifact.read_bytes()).hexdigest() != expected:
                raise RuntimeError(f"删除前文件已变更：{name}")
            artifact.unlink()
            removed.append(artifact)
        for scenario in scenarios:
            await session.delete(scenario)
        for dataset in datasets:
            await session.delete(dataset)
        await session.commit()
    except BaseException:
        # Full backup exists before any filesystem deletion. Restore partial files;
        # uncommitted DB mutations are rolled back by the session context manager.
        for artifact in removed:
            source = Path(manifest["backup_root"]) / "scripts" / artifact.relative_to(perf_script.workspace_root())
            shutil.copy2(source, artifact)
        raise
    return {"deleted_scenarios": len(scenarios), "deleted_datasets": len(datasets), "deleted_files": len(removed)}


async def main(args) -> None:
    async with async_session_factory() as db:
        if args.prepare:
            manifest = await review(db)
            args.prepare.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({
                "old_scenarios": len(manifest["scenario_ids"]),
                "old_datasets": manifest["dataset_count"],
                "backup_files": len(manifest["files"]),
                "preserved_scenarios": len(manifest["preserved_scenarios"]),
                "review_plan": str(args.prepare),
            }, ensure_ascii=False))
            return
        if args.backup:
            snapshot = await make_snapshot(db, args.backup)
            print(json.dumps({"backup_root": snapshot["backup_root"], "files": len(snapshot["files"]), "verified": snapshot["bundle_status"] == "verified"}, ensure_ascii=False))
            return
        if not args.apply.exists(): raise ValueError("备份清单不存在")
        manifest = json.loads(args.apply.read_text(encoding="utf-8"))
        result = await apply_snapshot(db, manifest)

        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", type=Path)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--apply", type=Path)
    cli = parser.parse_args()
    if sum(bool(value) for value in (cli.prepare, cli.backup, cli.apply)) != 1: raise SystemExit("prepare/backup/apply must be exclusive")
    asyncio.run(main(cli))
