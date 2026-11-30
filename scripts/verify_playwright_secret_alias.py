"""Local-only acceptance of Playwright MCP's native dotenv secret aliases.

Only a data: HTML fixture is used. No business site, existing Chrome, real
account or external download is involved. The browser writes its in-memory
page actions to a buffer that is never reported. stdout contains only neutral
tool metadata plus booleans that must be produced in the trusted Node host.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import _current_windows_sid


CLIENT = r"""
const {spawn, execFileSync} = require('node:child_process');
const child = spawn(process.execPath, [process.argv[1], '--ignore-roots',
  '--headless', '--isolated', '--browser', 'chromium',
  '--executable-path', process.env.LOCAL_CHROMIUM_PATH,
  '--no-sandbox', '--output-dir', process.env.LOCAL_RUN_DIR,
], {stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true});
const phases = [];
const pending = new Map();
let buffer = '', stderr = '', sequence = 0;
child.stdout.on('data', chunk => {
  buffer += chunk;
  for (;;) {
    const index = buffer.indexOf('\n');
    if (index < 0) break;
    const line = buffer.slice(0, index).trim();
    buffer = buffer.slice(index + 1);
    if (!line) continue;
    let message;
    try { message = JSON.parse(line); } catch { continue; }
    if (message.id && pending.has(message.id)) {
      pending.get(message.id)(message);
      pending.delete(message.id);
    }
  }
});
child.stderr.on('data', chunk => { stderr += chunk.toString(); });
const call = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++sequence;
  const timer = setTimeout(() => {
    pending.delete(id); reject(new Error('MCP timeout ' + method));
  }, 30000);
  pending.set(id, message => { clearTimeout(timer); resolve(message); });
  child.stdin.write(JSON.stringify({jsonrpc: '2.0', id, method, params}) + '\n');
});
const send = async (name, args = {}) => {
  const response = await call('tools/call', {name, arguments: args});
  return response.result || response;
};
const textOf = response => (response.content || [])
  .filter(block => block.type === 'text').map(block => block.text).join('\n');
const resultFor = (phase, response) => {
  const text = textOf(response);
  const result = {phase, is_error: Boolean(response.isError)};
  if (response.isError) result.error_kind = text.includes('Invalid input')
    ? 'invalid_tool_arguments' : 'tool_error';
  if (phase === 'snapshot' || phase === 'submitted_snapshot') {
    const rows = text.split(/\r?\n/);
    const password = rows.find(row => /\btextbox "Password"[^\n]*\[ref=e\d+\]/.test(row));
    result.password_target_found = Boolean(password);
    result.password_input_after_colon = password?.split(/\[ref=e\d+\]: /, 2)[1] !== undefined;
    const status = text.match(/\bstatus[^\n]*\[ref=e\d+\]: "(\d+)"/);
    result.submitted_length = status ? Number(status[1]) : undefined;
  }
  if (phase === 'fill') {
    result.public_alias_in_code = text.includes("process.env['TESTLAB_DATA_PASSWORD']");
    result.has_internal_snapshot_link = text.includes('[Snapshot](');
  }
  if (phase === 'close') result.closed = /closed|No open tabs/i.test(text);
  return result;
};
let timer;
const cancel = () => {
  if (process.platform === 'win32') {
    try { execFileSync('taskkill', ['/pid', String(child.pid), '/t', '/f'], {stdio: 'ignore'}); }
    catch {}
  } else child.kill('SIGKILL');
};
(async () => {
  timer = setTimeout(() => {
    phases.push({phase: 'error', message: 'local_protocol_timeout'});
    process.stdout.write(JSON.stringify(phases));
    cancel(); process.exit(2);
  }, 120000);
  try {
    await call('initialize', {protocolVersion: '2025-06-18', capabilities: {},
      clientInfo: {name: 'testlab-local-secret-acceptance', version: '1'}});
    child.stdin.write(JSON.stringify({jsonrpc: '2.0', method: 'notifications/initialized'}) + '\n');
    const catalog = await call('tools/list', {});
    phases.push({phase: 'catalog', tools: catalog.result.tools.map(tool => tool.name),
      browser_type_schema: catalog.result.tools.find(tool => tool.name === 'browser_type')?.inputSchema});
    phases.push(resultFor('navigate', await send('browser_navigate', {url: process.argv[2]})));
    const snapshot = await send('browser_snapshot', {});
    phases.push(resultFor('snapshot', snapshot));
    const password = textOf(snapshot).split(/\r?\n/)
      .find(row => /\btextbox "Password"[^\n]*\[ref=e\d+\]/.test(row))
      ?.match(/\[ref=(e\d+)\]/);
    if (!password) throw new Error('password_target_not_found');
    const fill = await send('browser_type', {target: password[1], element: 'Password',
      text: 'TESTLAB_DATA_PASSWORD', submit: true});
    phases.push(resultFor('fill', fill));
    phases.push(resultFor('submitted_snapshot', await send('browser_snapshot', {})));
    phases.push(resultFor('close', await send('browser_close', {})));
  } catch (error) {
    phases.push({phase: 'error', message: String(error.message).slice(0, 200)});
  } finally {
    clearTimeout(timer);
    child.stdin.end();
    const deadline = Date.now() + 5000;
    while (child.exitCode === null && Date.now() < deadline) {
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 25);
    }
    if (child.exitCode === null) cancel();
    child.stdout.destroy(); child.stderr.destroy();
    phases.push({phase: 'host', exited: child.exitCode !== null, stderr_present: Boolean(stderr)});
  }
  process.stdout.write(JSON.stringify(phases));
})();
"""


def _playwright_cli() -> Path:
    override = os.environ.get("TESTLAB_PLAYWRIGHT_CLI")
    if override:
        path = Path(override)
    else:
        path = REPO / "data" / "mcp-bin" / "playwright" / "node_modules" / "@playwright" / "mcp" / "cli.js"
    if not path.is_file():
        home = Path(os.environ["USERPROFILE"]) / "AppData" / "Local" / "npm-cache" / "_npx"
        candidates = [p for p in home.glob("*/node_modules/@playwright/mcp/cli.js")
                      if (p.parent / "package.json").is_file()
                      and '"version": "0.0.85"' in (p.parent / "package.json").read_text(encoding="utf-8")]
        if not candidates:
            raise RuntimeError("未找到既有 Playwright MCP 0.0.85，不下载或升级依赖")
        path = max(candidates, key=lambda p: p.stat().st_mtime)
    if not path.is_file():
        raise RuntimeError(f"Playwright MCP 入口不存在: {path}")
    return path.resolve()


def _chromium_executable() -> str | None:
    configured = os.environ.get("TESTLAB_CHROMIUM_EXECUTABLE")
    if configured:
        return configured
    if os.name != "nt":
        return None
    root = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"
    candidates = sorted(root.glob("chromium-*/chrome-win64/chrome.exe"),
                        key=lambda path: path.stat().st_mtime, reverse=True)
    return str(candidates[0]) if candidates else None


def run(output: Path) -> dict:
    work = output.parent / "run-local"
    work.mkdir(parents=True, exist_ok=True)
    secret_path = work / "playwright-secrets.env"
    # Includes two consecutive backslashes. A dotenv parser or ARIA snapshot
    # may escape them differently from the Python/JSON representation.
    synthetic = "local-only-\\\"-\\\\\n-secret-9631"
    expected_length = len(synthetic)
    try:
        secret_path.write_text("TESTLAB_DATA_PASSWORD=" + json.dumps(synthetic) + "\n", encoding="utf-8")
        if os.name == "nt":
            sid = _current_windows_sid()
            locked = subprocess.run(["icacls", str(secret_path), "/inheritance:r",
                                     "/grant:r", f"*{sid}:(R,W)"], stdin=subprocess.DEVNULL,
                                    capture_output=True, check=False)
            if locked.returncode:
                raise RuntimeError("无法限制本地合成凭据文件的 Windows 访问权限")
        else:
            secret_path.chmod(0o600)
        node = shutil.which("node")
        if not node:
            raise RuntimeError("未找到 Node，保留失败状态且不安装依赖")
        if os.name == "nt" and not _chromium_executable():
            raise RuntimeError("未找到现有 Chromium，不能访问外网或用户浏览器")
        env = {key: value for key, value in os.environ.items()
               if key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}}
        env.update({key: value for key, value in {
            "PLAYWRIGHT_MCP_SECRETS_FILE": str(secret_path),
            "LOCAL_CHROMIUM_PATH": _chromium_executable(), "LOCAL_RUN_DIR": str(work),
            "EXPECTED_SECRET_LENGTH": str(expected_length), "TEMP": str(work),
            "TMP": str(work), "TMPDIR": str(work), "PLAYWRIGHT_BROWSERS_PATH": "0",
        }.items() if value is not None})
        html = """<html><body><form>
<input aria-label='Password' type='password'><button type='submit'>Submit</button>
<output id='length'>0</output><script>
const field = document.querySelector('input');
document.querySelector('form').addEventListener('submit', event => {
  event.preventDefault(); document.querySelector('output').textContent = field.value.length;
});
</script></form></body></html>"""
        url = "data:text/html;base64," + base64.b64encode(html.encode()).decode()
        try:
            process = subprocess.run([node, "--eval", CLIENT, str(_playwright_cli()), url], env=env,
                                     stdin=subprocess.DEVNULL, capture_output=True,
                                     timeout=150, check=False)
        except subprocess.TimeoutExpired:
            return {"passed_all": False, "error": "本地隔离 Playwright MCP 验收超时",
                    "secret_file_removed": not secret_path.exists()}
    finally:
        secret_path.unlink(missing_ok=True)
    try:
        events = json.loads(process.stdout.decode("utf-8"))
    except json.JSONDecodeError:
        return {"passed_all": False, "error": "MCP host output was not JSON", "host_returncode": process.returncode,
                "stderr_present": bool(process.stderr), "secret_file_removed": not secret_path.exists()}
    phases = {item["phase"]: item for item in events if isinstance(item, dict)}
    successful = lambda name: phases.get(name, {}).get("is_error") is False
    tool_names = set(phases.get("catalog", {}).get("tools") or [])
    submitted = phases.get("submitted_snapshot", {})
    filled = phases.get("fill", {})
    unsafe = {"browser_evaluate", "browser_run_code_unsafe", "browser_console_messages",
              "browser_network_requests", "browser_take_screenshot"}
    checks = {
        "mcp_host_completed": process.returncode == 0 and phases.get("error") is None,
        "catalog_contains_required_tools": {"browser_type", "browser_snapshot", "browser_close"} <= tool_names,
        "navigation_not_mcp_error": successful("navigate"),
        "snapshot_available": successful("snapshot"),
        "dynamic_password_ref_found": bool(phases.get("snapshot", {}).get("password_target_found")),
        "fill_not_mcp_error": successful("fill"),
        "native_public_alias_in_code": filled.get("public_alias_in_code") is True,
        "page_received_expected_input_length": submitted.get("submitted_length") == expected_length,
        "browser_closed": successful("close") and phases.get("close", {}).get("closed") is True,
        "host_exited": phases.get("host", {}).get("exited") is True,
        "private_file_removed": not secret_path.exists(),
    }
    return {"schema_version": 1, "passed_all": all(checks.values()), "checks": checks,
            "tool_phases": [item["phase"] for item in events],
            "dsh_catalog_filter_still_required": sorted(unsafe & tool_names),
            "native_snapshot_output_free_form_by_default": filled.get("has_internal_snapshot_link") is True,
            "post_submit_page_displays_input": bool(submitted.get("password_input_after_colon")),
            "post_submit_structural_evidence": {key: submitted.get(key) for key in (
                "is_error", "password_target_found", "submitted_length")},
            "expected_input_length": expected_length,
            "report_free_form_suppressed": True, "secret_file_removed": not secret_path.exists()}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=REPO / "data" / "playwright_secret_alias_local.json")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = run(args.output)
    except Exception as exc:
        result = {"schema_version": 1, "passed_all": False, "error": str(exc)[:240]}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["passed_all"])


if __name__ == "__main__":
    raise SystemExit(main())
