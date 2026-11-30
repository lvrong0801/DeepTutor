import { DOMAIN_ID, TestcaseDomainError, createDomainEnvelope, createSessionObservation, domainRecordSchema, } from "../contracts.js";
export function committedObservation(event, options = {}) {
    if (event.type !== 'tool/result' || event.data.meta === undefined || event.data.message.isError === true)
        return {};
    const meta = event.data.meta;
    if (typeof meta !== 'object' || meta === null || !('domain' in meta) || meta.domain !== DOMAIN_ID)
        return {};
    const candidate = domainRecordSchema.safeParse(meta);
    if (!candidate.success || event.data.error !== undefined
        || options.runId !== undefined && candidate.data.runId !== options.runId
        || event.data.message.toolCallId.length === 0
        || candidate.success && candidate.data.toolCallId !== event.data.message.toolCallId) {
        return { error: new TestcaseDomainError('Rejected invalid testcase metadata or native tool attribution', 'protocol_error') };
    }
    // SessionEvent deliberately has no Session ID. A projection folds the native
    // record; only a Session-bound live/replay adapter produces a Host envelope.
    return { envelope: options.sessionId === undefined
            ? createSessionObservation(candidate.data, event.seq)
            : createDomainEnvelope(candidate.data, options.sessionId, event.seq) };
}
export function committedToolResult(event, sessionId, runId) {
    const result = committedObservation(event, { sessionId, runId });
    if (result.error !== undefined)
        throw result.error;
    return result.envelope;
}
export function executionIdentity(exec) {
    if (exec.agent === undefined)
        throw new TestcaseDomainError('[permission_denied] this domain tool requires an owning Agent Session', 'permission_denied');
    if (exec.callId.length === 0 || exec.rootCallId.length === 0) {
        throw new TestcaseDomainError('[permission_denied] this domain tool requires native call attribution', 'permission_denied');
    }
    return { callId: exec.callId, rootCallId: exec.rootCallId, sessionId: exec.agent.session.id, signal: exec.signal };
}
/** Preserve native persisted events at the handle; only Bridge consumes this narrower view. */
export function bindTestcaseReplay(handle, binding) {
    return {
        async read(offset, limit) {
            const page = await handle.read(offset, limit);
            const events = page.events.map(event => {
                const { envelope, error } = committedObservation(event, { sessionId: binding.sessionId, runId: binding.runId });
                if (error !== undefined)
                    throw error;
                if (envelope !== undefined && envelope.data.testCase.project_id !== binding.projectId) {
                    throw new TestcaseDomainError('Persisted tail violates the project binding', 'protocol_error');
                }
                return envelope === undefined ? { seq: event.seq } : { seq: event.seq, envelope };
            });
            return { events };
        },
    };
}
//# sourceMappingURL=events.js.map