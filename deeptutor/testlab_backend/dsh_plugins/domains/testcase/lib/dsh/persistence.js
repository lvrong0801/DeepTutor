import { readPersistedBridgeTail as readPersistedPortTail } from "../bridge.js";
import { bindTestcaseReplay } from "./events.js";
export { bindTestcaseReplay } from "./events.js";
/** A version-sensitive SessionHandle at this boundary; pure tail folding is below it. */
export async function readPersistedBridgeTail(handle, binding, offset = 0, limit = 1024) {
    const reader = bindTestcaseReplay(handle, binding);
    try {
        return await readPersistedPortTail({
            read: (from, size) => reader.read(from, size),
        }, offset, limit);
    }
    finally {
        await handle.close();
    }
}
//# sourceMappingURL=persistence.js.map