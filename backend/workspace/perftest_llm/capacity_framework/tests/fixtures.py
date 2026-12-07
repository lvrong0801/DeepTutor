"""Zero-network evidence fixture; never used by the production CLI."""
from capacity_kit.contracts import canonical, sha_bytes


def complete_evidence_window(plan, audit, concurrency, wall_start, client_factory=None):
    """Synthetic raw rows exercise the exact production reader, not a model."""
    task_count = max(100 if plan["form"] == "agent" else 20, concurrency * 2)
    turns = plan["workload"]["turns"]
    for task_index in range(task_count):
        task_id = f"fixture-{plan['scenario_id']}-{plan['run_id']}-{concurrency}-{task_index}"
        start = wall_start + plan["scan"]["discard_s"] + .001 + task_index * .000001
        messages = [{"role": "user", "content": f"fixture-input-{task_id}"}]
        snapshots, hashes = [], []
        for turn in range(1, turns + 1):
            snapshots.append({"call": turn, "messages": [
                {"role": row["role"], "tool_call_id": row.get("tool_call_id"),
                 "response_id": row.get("response_id"),
                 "content_sha256": sha_bytes(row["content"].encode())}
                for row in messages]})
            started = start + (turn - 1) * .001
            text = f"synthetic-response-{task_id}-{turn}"
            rid = f"fixture-response-{task_id}-{turn}"
            request = sha_bytes(canonical([m["role"] for m in messages]).encode())
            raw = sha_bytes(f"fixture-protocol-{rid}".encode())
            chain = sha_bytes(canonical({"request_sha256": request, "response_id": rid,
                                          "raw_response_sha256": raw}).encode())
            hashes.append(chain)
            audit.request({"task_id": task_id, "turn": turn, "model_id": plan["model_id"],
                "started": started, "ended": started + .0002, "first_token": started + .0001,
                "ttft_ms": .1, "tpot_ms": .01, "e2e_ms": .2, "itl_ms": None,
                "input_tokens": 8192,
                "output_tokens": 1024, "cached_tokens": 0, "cache_evidence_status": "observed",
                "technical_success": 1, "finish_reason": "length", "success": 1,
                "diagnostic_sha256": None, "diagnostic_bytes": None,
                "terminal_observed": 1, "error_class": None, "server_response_id": rid,
                "chain_sha256": chain, "raw_response_sha256": raw,
                "response_text_sha256": sha_bytes(text.encode()),
                "tool_context_kind": "none" if plan["form"] == "dataset" else "synthetic_context_only",
                "request_sha256": request})
            messages.append({"role": "assistant", "content": text, "response_id": rid})
            if plan["form"] == "agent" and turn < turns:
                messages.extend([{"role": "tool", "tool_call_id": f"synthetic-context-{turn + 1}",
                                  "content": "fixture-synthetic-context"},
                                 {"role": "user", "content": "continue"}])
        ended = start + (turns + 2) * .001
        chain_hash = sha_bytes(canonical(hashes).encode())
        audit.task({"task_id": task_id, "expected_turns": turns, "completed_turns": turns,
            "task_started": start, "task_ended": ended, "e2e_ms": float((turns + 2)),
            "natural_terminal_in_window": 1, "technically_complete": 1, "error_count": 0,
            "task_success": 1, "request_slo_goodput": 1,
            "model_time_ms": float(turns), "technically_complete_calls": turns, "chain_complete": 1,
            "message_chain_sha256": chain_hash})
        audit.chain(task_id, turns, snapshots, chain_hash)
    audit.connection.commit()
    return {"execution_complete": True, "fixture": "ZERO_NETWORK_EVIDENCE_NOT_MODEL_LOAD"}
