import test from "node:test";
import assert from "node:assert/strict";

import { login, register } from "../lib/auth";


test("login preserves the frontend proxy's authentication error message", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json(
    {
      success: false,
      error: "unauthorized",
      message: "Incorrect username or password",
    },
    { status: 401 },
  );
  try {
    const result = await login("__login_connectivity_probe__", "intentionally-invalid");
    assert.deepEqual(result, { ok: false, error: "Incorrect username or password" });
  } finally {
    globalThis.fetch = originalFetch;
  }
});


test("FastAPI detail remains preferred on login, and register also supports proxy errors", async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json(
      { detail: "Existing FastAPI error", message: "Proxy wrapper" },
      { status: 401 },
    );
    assert.equal((await login("probe", "invalid")).error, "Existing FastAPI error");

    globalThis.fetch = async () => Response.json(
      { success: false, error: "validation_error", message: "Registration is closed" },
      { status: 400 },
    );
    assert.equal((await register("probe", "invalid")).error, "Registration is closed");
  } finally {
    globalThis.fetch = originalFetch;
  }
});
