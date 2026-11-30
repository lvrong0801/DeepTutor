/**
 * Official Cordis Loader namespace for the currently verified DSH baseline.
 * This is the only broad DSH integration surface. Stable domain contracts,
 * Provider and Host envelopes remain available through their own entrypoints.
 * A future engine adapter must pass the same invariant suite before enabling it.
 */
export * from "./dsh/runtime.js";
export { createTestcaseTools } from "./dsh/tools.js";
export { committedToolResult, executionIdentity } from "./dsh/events.js";
export { readPersistedBridgeTail } from "./dsh/persistence.js";
//# sourceMappingURL=index.js.map