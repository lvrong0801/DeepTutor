import { TESTCASE_SCHEMA, testCaseViewSchema, testcaseStateSchema, } from "./contracts.js";
import { foldTestcaseEnvelope } from "./records.js";
export const EMPTY_TESTCASE_STATE = {
    schema: TESTCASE_SCHEMA,
    latestSaved: null,
    records: [],
    counts: { reads: 0, saves: 0 },
};
export function emptyTestcaseState() {
    return structuredClone(EMPTY_TESTCASE_STATE);
}
/** Stable, synchronous fold. A real DSH adapter supplies committed observations. */
export function foldTestcaseEvent(state, event, binding) {
    return foldTestcaseEnvelope(state, event.envelope, binding === undefined ? undefined : { runId: binding.runId, projectId: binding.projectId });
}
/** Serializable definition vocabulary; only DSH registration consumes it as a native definition. */
export const testcaseProjectionDefinition = {
    key: 'testcase',
    stateVersion: 1,
    stateSchema: testcaseStateSchema,
    init: emptyTestcaseState,
    apply: foldTestcaseEvent,
    wire: {
        viewSchema: testCaseViewSchema,
        view: (state) => ({ latestSaved: state.latestSaved, counts: state.counts }),
    },
};
export function boundTestcaseProjectionDefinition(binding) {
    return {
        ...testcaseProjectionDefinition,
        apply: (state, event) => foldTestcaseEvent(state, event, binding),
    };
}
export function projectPersistedEvents(events, binding) {
    let state = emptyTestcaseState();
    for (const event of events)
        state = foldTestcaseEvent(state, event, binding);
    return state;
}
//# sourceMappingURL=projection.js.map