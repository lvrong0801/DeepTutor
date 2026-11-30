import assert from "node:assert/strict";
import test from "node:test";
import { daemonErrorDetail } from "../features/testlab/legacy/components/web-tests/bsk-daemon-error";

test("daemon startup errors retain the final actionable error", () => {
  assert.equal(daemonErrorDetail({
    stderr: "Traceback:\n  File \"daemon.py\", line 1\nPermissionError: log write denied\n",
  }), "PermissionError: log write denied");
});

test("an empty daemon error keeps a useful fallback", () => {
  assert.equal(daemonErrorDetail({}), "未知错误");
});
