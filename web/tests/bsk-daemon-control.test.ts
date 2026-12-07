import assert from "node:assert/strict";
import test from "node:test";
import { daemonErrorDetail, readActionError } from "../features/testlab/legacy/components/web-tests/bsk-daemon-error";

test("daemon startup errors retain the final actionable error", () => {
  assert.equal(daemonErrorDetail({
    stderr: "Traceback:\n  File \"daemon.py\", line 1\nPermissionError: log write denied\n",
  }), "PermissionError: log write denied");
});

test("stdout startup errors retain the real error alongside a recovery hint", () => {
  assert.equal(daemonErrorDetail({
    stdout: "detached 启动失败: [WinError 5] 拒绝访问。\n请用独立 PowerShell 启动。",
  }), "detached 启动失败: [WinError 5] 拒绝访问。 请用独立 PowerShell 启动。");
});

test("an empty daemon error keeps a useful fallback", () => {
  assert.equal(daemonErrorDetail({}), "未知错误");
});

test("HTTP startup errors retain the backend detail", async () => {
  const response = new Response(JSON.stringify({ detail: "daemon start failed: access denied" }), {
    status: 500, headers: { "content-type": "application/json" },
  });
  assert.equal(await readActionError(response), "HTTP 500: daemon start failed: access denied");
});

test("opaque HTTP startup errors do not collapse to unknown", async () => {
  assert.equal(await readActionError(new Response("upstream unavailable", { status: 502 })),
    "HTTP 502: upstream unavailable");
  assert.equal(await readActionError(new Response(null, { status: 500 })),
    "HTTP 500: 接口未返回可解析的错误详情");
});
