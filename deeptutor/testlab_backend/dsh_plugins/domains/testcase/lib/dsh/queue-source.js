import { createLiveTestcaseEventStream } from "./live-session.js";
/** Keep Agent listeners out of the queue's stable event/ack algorithm. */
export function createTestcaseEventSource(owner, agent, binding, queue) {
    const sink = envelope => { queue.observe(envelope); };
    return createLiveTestcaseEventStream(owner, agent, binding, sink);
}
//# sourceMappingURL=queue-source.js.map