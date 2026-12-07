#!/usr/bin/env python3
"""Structural/offline delivery check. It never contacts a gateway."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    skill = Path(__file__).resolve().parents[1]
    root = skill.parents[1]
    assert (skill / "SKILL.md").is_file()
    text = (skill / "SKILL.md").read_text(encoding="utf-8")
    assert "agent_created: true" in text
    assert "TODO" not in text
    for reference in ("operator-contract.md", "workloads-and-slo.md", "report-contract.md",
                      "recovery-and-evidence.md", "production-checklist.md"):
        assert (skill / "references" / reference).is_file(), reference
        assert (skill / "references" / reference).stat().st_size > 1000, reference
    assert (skill / "assets" / "prompts.md").is_file()
    for folder in ("scripts", "references", "assets"):
        for source in (skill / folder).iterdir():
            if source == Path(__file__).resolve():
                continue
            if source.is_file() and source.suffix in {".py", ".md", ".txt"}:
                content = source.read_text(encoding="utf-8")
                for unwanted in ("TODO", "This is a placeholder", "Replace with actual"):
                    assert unwanted not in content, f"{source}: template content remains"
    for form in ("dataset", "agent"):
        config = json.loads((root / "configs" / "model-capacity.example.json").read_text(encoding="utf-8"))
        if form == "dataset":
            config.update(form="dataset", slo={
                "profile_id": "dataset_8k_1k", "unit": "concurrent_requests",
                "request_ttft_p99_ms": 2000.0, "request_tpot_p99_ms": 80.0,
                "request_slo_basis": "request_ttft_and_tpot_limits",
                "task_e2e_p95_ms": 10000.0, "complete_task_success_pct": 99.0,
                "technical_error_pct": 1.0, "tool_execution": "none",
                "status": "recommended_test_target_not_signed_business_sla"},
                workload={"input_tokens": 8192, "output_tokens": 1024, "turns": 1,
                          "tool_execution": "none", "cache_state": "warm_candidate"})
        with tempfile.TemporaryDirectory(prefix="capacity-skill-check-") as temp:
            config_file = Path(temp) / (form + ".json")
            config_file.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            config.update(run_id=form)
            config_file.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            output = Path(temp) / config["scenario_id"] / config["run_id"]
            result = subprocess.run([sys.executable, str(root / "capacity.py"), "validate",
                                    "--config", str(config_file), "--output-root", str(output)],
                                    check=False, capture_output=True, text=True)
            if result.returncode:
                raise RuntimeError(f"{form} validate failed ({result.returncode}): {result.stderr.strip()}")
            parsed = json.loads(result.stdout)
            assert parsed["valid"] is True and parsed["mode"] == "simulated"
            assert parsed["no_requests_issued"] is True
    print(json.dumps({"status": "ok", "network_model_requests": 0,
                      "checks": ["skill_metadata_and_references", "dataset_validate", "agent_validate"],
                      "notice": "offline structural checks, not a production acceptance"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()