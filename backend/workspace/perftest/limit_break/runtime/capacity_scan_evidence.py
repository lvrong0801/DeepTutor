"""Per-tier service-side evidence; unavailable observations remain explicit unknown."""
from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

MARKERS = {
    "gateway_admin_limit": ("rate_limit", "quota_exceeded", "too many requests",
                            "http 429", '"code":"429"', '"code": "429"'),
    "service_fault": ("no_available_workers", "system_cpu_overloaded"),
    "stream_integrity_error": ("TransferEncodingError", "ClientPayloadError",
                               "Not enough data to satisfy transfer length header",
                               "stream lacks an explicit finish_reason", "stream_integrity_error"),
}
AUTH_RE = re.compile(r"(?i)(bearer\s+|authorization[\"' ]*[:=][\"' ]*|sk-)[A-Za-z0-9._~+/=-]+")


def redact(text: str) -> str:
    return AUTH_RE.sub("[REDACTED]", str(text))


def anomalous_log_paths(tier: Path, result: dict) -> list[Path]:
    """Exclude higher tier logs, not just different c-number prefixes."""
    suffixes = []
    for filename in result.get("raw_result_files") or []:
        match = re.fullmatch(r"c(\d+)\.k(\d+)\.json", filename)
        if not match:
            raise RuntimeError("merged result has an unresolvable raw shard ledger")
        suffixes.append(f"-c{match[1]}.k{match[2]}")
    paths = []
    for directory in sorted({path.parent for path in (tier / "evalscope").glob("*/benchmark.log")}):
        name = directory.name
        belongs = any(name.endswith(suffix) for suffix in suffixes) if suffixes else bool(
            re.search(rf"-c{int(result['concurrency'])}(?:\.k\d+)?(?:-|$)", name))
        if not suffixes and not result.get("shards"):
            # A c8 directory must never inherit c16, c32, ... observations.
            belongs = bool(re.search(rf"-c{int(result['concurrency'])}(?:\.k\d+)?(?:-|$)", name)
                           and not re.search(r"-c\d+\.k\d+", name))
        if belongs:
            paths.extend(directory.glob("benchmark.log"))
    return paths


def anomaly_lines(tier: Path, result: dict, limit: int = 100) -> tuple[int, list[dict]]:
    hits = []
    for path in anomalous_log_paths(tier, result):
        for index, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            lowered = line.lower()
            if any(marker.lower() in lowered for values in MARKERS.values() for marker in values):
                hits.append({"file": path.name, "line": index, "text": redact(line[:1600])})
    return len(hits), hits[:limit]


def bound_agent_audit(tier: Path, result: dict) -> Path | None:
    """Resolve only the filename committed in this result, never a sibling DB."""
    audit_name = result.get("audit_file")
    if audit_name is None:
        # Before the v2 filename ledger, only the conventional path can be
        # inferred. Indexed recovery audits always carry their explicit name.
        audit_name = f"agent_c{int(result['concurrency'])}.db"
    if not isinstance(audit_name, str) or not audit_name \
            or Path(audit_name).name != audit_name or audit_name in {".", ".."}:
        if "audit_file" in result:
            raise RuntimeError("Agent audit filename must be a single safe path component")
        return None
    directory = (tier / "audit").resolve()
    path = (directory / audit_name).resolve()
    if path.parent != directory or path.is_symlink():
        raise RuntimeError("bound Agent audit must stay in this tier's audit directory")
    if not path.is_file():
        # Metric-only/legacy records carry no v2 byte-identity contract. The
        # redacted v2 replay rejects a missing audit independently and strictly.
        if result.get("audit_contract") == "agent-audit-v2":
            raise RuntimeError("bound v2 Agent audit must be an ordinary file")
        return None
    return path


def agent_anomalies(tier: Path, result: dict) -> dict:
    """Read errors only from the immutable audit bound to this exact result."""
    import sqlite3
    totals = {key: 0 for key in MARKERS}
    samples = []
    path = bound_agent_audit(tier, result)
    if path is None:
        return {"counts": totals, "samples": samples}
    for db_path in (path,):
        with closing(sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)) as con:
            for error, detail in con.execute(
                    "select error,error_detail from request_trace where error is not null"):
                combined = f"{error or ''} {detail or ''}"
                for flag, markers in MARKERS.items():
                    if any(marker.lower() in combined.lower() for marker in markers):
                        totals[flag] += 1
                        if len(samples) < 100:
                            samples.append({"file": db_path.name, "error": error,
                                            "text": redact((detail or "")[:1600])})
    return {"counts": totals, "samples": samples}


def current_gpu(sid: str, start: float, end: float) -> dict:
    import grafana_embed as embed
    client = embed._Client()
    return embed.capture_gpu_window(client, sid, embed._model_key(sid),
                                    embed.MODEL_LABEL[embed._model_key(sid)], start, end)


def collect(plan: dict, result: dict, result_path: Path) -> dict:
    tier = result_path.parent
    total, samples = anomaly_lines(tier, result)
    agent_counts = {key: 0 for key in MARKERS}
    if plan["form"] == "agent":
        agent = agent_anomalies(tier, result)
        agent_counts, agent_samples = agent["counts"], agent["samples"]
        samples.extend(agent_samples)
        total += sum(agent_counts.values())
    evidence = {
        "schema": "capacity-service-evidence-v2", "sid": plan["sid"],
        "form": plan["form"], "concurrency": int(result["concurrency"]),
        "reverify_attempt": int(result.get("reverify_attempt") or 0),
        "t_start": result.get("t_start"), "t_end": result.get("t_end"),
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "result_file": result_path.name, "result_sha256": hashlib.sha256(result_path.read_bytes()).hexdigest(),
        "anomaly_log_count": total, "anomaly_log_samples": samples,
        "error_counts_from_audit": agent_counts,
        "service_observation": {"available": False, "reason": "not_collected"},
        "gpu_observation": {"scope": "unknown", "reason": "not_collected"},
    }
    if os.environ.get("CAPACITY_DISABLE_MONITOR") != "1":
        try:
            evidence["gpu_observation"] = current_gpu(
                plan["sid"], float(result["t_start"]), float(result["t_end"]))
        except Exception as exc:
            evidence["gpu_observation"] = {"scope": "unknown", "error": type(exc).__name__}
        try:
            import grafana_embed
            observed = grafana_embed.capture_tier_window(
                plan["sid"], float(result["t_start"]), float(result["t_end"]))
            if observed:
                evidence["service_observation"] = {"available": True, "window": observed}
            else:
                evidence["service_observation"] = {
                    "available": False,
                    "reason": "no current SGLang/Grafana observation or credential unavailable"}
        except Exception as exc:
            evidence["service_observation"] = {"available": False, "error": type(exc).__name__}
    else:
        evidence["service_observation"]["reason"] = "offline fixture: monitor disabled"
        evidence["gpu_observation"]["reason"] = "offline fixture: monitor disabled"
    scope = evidence["gpu_observation"].get("scope") or ""
    scope_verified = (bool(evidence["gpu_observation"].get("summary"))
                      and any(tag in scope.lower() for tag in ("exclusive_model", "single_capacity_unit")))
    evidence["independent_model_resources_observed"] = scope_verified
    evidence["resource_scope_note"] = (
        "independent model/capacity-unit boundary" if scope_verified else
        "host/GPU aggregate cannot prove exclusive model resources or headroom")
    evidence_dir = tier / ("service_evidence_r1" if result.get("reverify_attempt") else "service_evidence")
    evidence_dir.mkdir(exist_ok=True)
    target = evidence_dir / f"c{result['concurrency']}.json"
    pending = target.with_suffix(".pending")
    if target.exists() or pending.exists():
        raise RuntimeError("do not overwrite existing per-tier service evidence")
    pending.write_text(json.dumps(evidence, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    pending.replace(target)
    return {
        "file": str(target.relative_to(tier)),
        "sglang_observable": evidence["service_observation"].get("available", False) is True,
        "gpu_observable": bool(evidence["gpu_observation"].get("summary")),
        "unknown_resources": not evidence["gpu_observation"].get("summary"),
        "independent_model_resources_observed": scope_verified,
        "anomaly_log_count": total,
    }
