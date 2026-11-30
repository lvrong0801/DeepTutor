import { committedToolResult } from "./events.js";
/** Native committed-event subscription; queue ordering is engine-neutral. */
export function createLiveTestcaseEventStream(owner, agent, binding, sink) {
    // The Agent scope controls event visibility; the exact listener disposer
    // belongs to the domain's rollback and domain-only unload boundary.
    return owner.on('session/event', (session, event) => {
        if (session.id !== agent.session.id)
            return;
        try {
            const envelope = committedToolResult(event, binding.sessionId, binding.runId);
            if (envelope !== undefined)
                sink(envelope);
        }
        catch {
            sink(new Error('Testcase bridge rejected invalid domain metadata; Host reconciliation is required'));
        }
    });
}
//# sourceMappingURL=live-session.js.map