"""Run the real guard through node:test, not an incompatible Vitest wrapper."""

import subprocess
from pathlib import Path

import pytest


def test_web_guard_node_suite_uses_the_production_preload(tmp_path, monkeypatch):
    from deeptutor.testlab_backend.provider import agent_contracts
    from deeptutor.testlab_backend.provider.host_integration import install_web_guard_preload

    repo = Path(__file__).resolve().parents[4]
    package = repo / "deeptutor/testlab_backend/agents/web_mcp"
    node = "D:/Node.js/node.exe"
    monkeypatch.setenv("TESTLAB_DSH_NODE_BIN", node)
    monkeypatch.setattr(agent_contracts.shutil, "which", lambda _name: "C:/missing-host-node.exe")
    preload = tmp_path / "preload.cjs"
    preload.write_text("globalThis.preservedWebPreload = true;\nprocess.stdout.write('web-preload-ready\\n');\n", encoding="utf-8")
    # Match dsh_assets.py's initial no-argument preload call against the real
    # manifest and pinned CLI. A host PATH fallback would point to a missing exe.

    install_web_guard_preload(preload, package)
    installed = preload.read_text(encoding="utf-8")
    assert installed.count("preservedWebPreload") == 1
    assert installed.count("web-preload-ready") == 1
    assert installed.count("const webPeerURLs =") == 1
    assert "|| webPeerURLs === 'webPeerURLs' &&" not in installed
    assert "!(context.parentURL.startsWith(webPeerURLsPackageURL)" not in installed
    assert "dsh_tool_guard.js" in installed and "dsh_tool_policy.mjs" in installed
    assert "TESTLAB_DSH_TESTCASE" not in installed
    assert "__testlabTestcase" not in installed
    with pytest.raises(RuntimeError, match="already installed"):
        install_web_guard_preload(preload, package, node_bin=node)
    assert preload.read_text(encoding="utf-8") == installed

    # Native node:test knows this file's suites. Vitest would silently discover none.
    result =     subprocess.run([
        node, "--import", "file:///" + preload.as_posix(), "--experimental-strip-types", "--test",
        str(Path(__file__).with_name("dsh_tool_guard.spec.ts")),
    ], cwd=repo, capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stdout[-12000:] + result.stderr[-8000:]
    assert result.stdout.count("web-preload-ready") == 1
    # Node 24's casual reporter can write to either stream depending on capture.
    report = result.stdout + result.stderr
    import re
    summary = re.search(r"ℹ tests (\d+).*?ℹ pass (\d+).*?ℹ fail (\d+)", report, re.DOTALL)
    assert summary is not None, report[-4000:]
    total, passed, failed = map(int, summary.groups())
    assert total >= 18, "原浏览器路由回归必须完整运行，不能缩减覆盖"
    assert passed == total and failed == 0
