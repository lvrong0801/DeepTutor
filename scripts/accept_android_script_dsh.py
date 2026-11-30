"""Drive the existing Android MCP runner through a real DSH AgentLoop.

Actual Vitest executes a harmless fixture. No ADB/phone UI action, MinIO upload,
shared database, target website or external model is used.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
from pathlib import Path
from time import monotonic
from uuid import uuid4

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
NODE = Path("D:/Node.js/node.exe")
TEST = ROOT / "deeptutor/testlab_backend/dsh_plugins/domains/android/test/script-agent-loop.test.ts"
SCRIPT = ROOT / "backend/workspace/android/tests/android_dsh_smoke.spec.ts"


async def main() -> None:
    work = Path(os.environ.get(
        "TESTLAB_ANDROID_ACCEPTANCE_WORK",
        str(ROOT / "data/tmp/android-script-acceptance" / uuid4().hex[:12]),
    ))
    work.mkdir(parents=True, exist_ok=True)
    script_path = work / "tests" / "smoke.spec.ts"
    script_path.parent.mkdir(exist_ok=True)
    script_path.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    from deeptutor.testlab_backend.config.settings import settings
    settings.android_workspace_root = str(work)
    # This harmless fixture does not need a vision credential or model side
    # effect. Clearing the computed fallback only affects this test process.
    settings.midscene_model_api_base = ""
    os.environ["TESTLAB_ANDROID_PROOF"] = str(work / "actual-vitest-proof.json")
    from deeptutor.testlab_backend.agents.mcp import testlab_agent_mcp as bridge

    # The original tool reads its environment from this MCP process, not from
    # Node's later subprocess environment. Both use the selected existing Node.
    os.environ["PATH"] = f"{NODE.parent}{os.pathsep}{os.environ.get('PATH', '')}"
    tools = bridge.load_agent_tools("android")
    bridge.mcp._name = "testlab_android"
    bridge.mcp._mcp_server.name = "testlab_android"
    bridge._register_langchain_tool(tools["execute_android_script"], "execute_android_script")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        bridge.mcp.http_app(path="/mcp", transport="streamable-http"),
        host="127.0.0.1", port=port, log_level="warning", access_log=False,
    ))
    mcp_task = asyncio.create_task(server.serve())
    node_process: asyncio.subprocess.Process | None = None
    stdout = (work / "node.stdout.log").open("wb")
    stderr = (work / "node.stderr.log").open("wb")
    try:
        session_id = f"session-{uuid4()}"
        binding = {
            "protocol": "testlab.android.runtime.v1", "runId": str(uuid4()),
            "projectId": "ANDROID-LOCAL", "userId": "local-android-acceptance",
            "sessionId": session_id, "executable": str(NODE),
            "deviceIds": ["emulator-5554"], "auditFile": str(work / "adb-audit.jsonl"),
            "scriptWorkspace": str(work), "scriptTimeoutSeconds": 60,
            "timeoutMs": 3000, "outputMaxBytes": 4096, "maxConcurrent": 1,
        }
        binding_file = work / "binding.json"
        binding_file.write_text(json.dumps(binding), encoding="utf-8")
        evidence_file = work / "evidence.json"
        env = {**os.environ,
            "TESTLAB_ANDROID_SCRIPT_CONFIG": str(binding_file),
            "TESTLAB_ANDROID_MCP_URL": f"http://127.0.0.1:{port}/mcp",
            "TESTLAB_ANDROID_SCRIPT_PATH": str(script_path),
            "TESTLAB_ANDROID_EVIDENCE": str(evidence_file),
            "TESTLAB_ANDROID_PROOF": str(work / "actual-vitest-proof.json"),
            "TESTLAB_API_WORKSPACE_ROOT": str(work),
            "TESTLAB_BIZ_MCP_SERVER_NAME": "testlab_android",
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            # Use the existing Node installation chosen by the verification
            # environment; do not mutate the machine's PATH or replace npx.
            "PATH": f"{NODE.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        }
        deadline = monotonic() + 25
        while True:
            if mcp_task.done():
                await mcp_task
            try:
                _reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                await writer.wait_closed()
                break
            except OSError:
                if monotonic() > deadline:
                    raise RuntimeError("isolated Android MCP did not become ready")
                await asyncio.sleep(0.1)
        node_process = await asyncio.create_subprocess_exec(
            str(NODE), "--experimental-transform-types", "--test", str(TEST),
            cwd=str(ROOT), env=env, stdout=stdout, stderr=stderr,
        )
        try:
            await asyncio.wait_for(node_process.wait(), timeout=120)
        except TimeoutError:
            if node_process.returncode is None:
                node_process.terminate()
                await asyncio.wait_for(node_process.wait(), timeout=20)
            raise
        stdout.close(); stderr.close()
        if node_process.returncode:
            raise RuntimeError((work / "node.stdout.log").read_text(encoding="utf-8", errors="replace")[-8000:]
                + (work / "node.stderr.log").read_text(encoding="utf-8", errors="replace")[-4000:])
        evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
        proof = json.loads((work / "actual-vitest-proof.json").read_text(encoding="utf-8"))
        assert evidence["outcome"] == "completed" and evidence["returnCode"] == 0
        assert evidence["deviceId"] == proof["deviceId"] == "emulator-5554"
        assert evidence["guardRejected"] is True
        print("ACTUAL_ANDROID_SCRIPT_DSH", json.dumps({
            **evidence, "evidenceDir": str(work), "device": "simulated-id-only",
            "reportUploaded": False, "minioUsed": False,
        }), flush=True)
    finally:
        stdout.close(); stderr.close()
        if node_process is not None and node_process.returncode is None:
            node_process.terminate()
            await asyncio.wait_for(node_process.wait(), timeout=20)
        server.should_exit = True
        await asyncio.wait_for(mcp_task, timeout=20)


if __name__ == "__main__":
    asyncio.run(main())
