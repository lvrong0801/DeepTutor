import { z } from 'zod';
export const API_SCENARIO_RUN_SCHEMA = 'api/scenario-run.v1';
export const API_SCENARIO_PROJECTION = 'api-scenarios';
export const SCENARIO_TOOL_NAME = 'mcp__testlab_api__execute_scenario';
const uuid = z.uuid();
const runMetadataSchema = z.strictObject({
    schema: z.literal(API_SCENARIO_RUN_SCHEMA),
    scenarioId: uuid,
    projectId: uuid,
    runId: uuid,
    identifier: z.string().min(1).max(128),
    status: z.enum(['completed', 'failed']),
    totalSteps: z.number().int().min(0),
    passedSteps: z.number().int().min(0),
    failedSteps: z.number().int().min(0),
    durationMs: z.number().int().min(0).nullable(),
    steps: z.array(z.strictObject({
        order: z.number().int().min(1), status: z.string().min(1).max(64),
        durationMs: z.number().int().min(0).nullable(),
        errorMessage: z.string().max(4000).nullable(),
    })),
    toolCallId: z.string().min(1).max(256),
});
/** Validate only the existing execute_scenario choices, never its business execution. */
export function boundScenarioForArguments(value, binding) {
    if (!value || typeof value !== 'object' || Array.isArray(value))
        return undefined;
    const args = value;
    if (typeof args.scenario_id !== 'string')
        return undefined;
    const scenario = binding.scenarios.find(row => row.scenarioId === args.scenario_id);
    if (scenario === undefined || scenario.projectId !== binding.projectId)
        return undefined;
    if (args.variables !== undefined && (!args.variables || typeof args.variables !== 'object' || Array.isArray(args.variables)))
        return undefined;
    const baseUrl = args.base_url;
    // The Host-authorized execution origin must be explicit; an empty legacy
    // default is not an authorization to infer another target.
    if (!binding.targets.length || typeof baseUrl !== 'string' || !baseUrl.trim())
        return undefined;
    try {
        const url = new URL(baseUrl);
        if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password
            || url.search || url.hash || !binding.targets.some(target => new URL(target.origin).origin === url.origin))
            return undefined;
    }
    catch {
        return undefined;
    }
    return { schema: API_SCENARIO_RUN_SCHEMA, projectId: scenario.projectId, scenarioId: scenario.scenarioId };
}
function contentText(message) {
    return (message?.content ?? []).filter((block) => block.type === 'text' && typeof block.text === 'string')
        .map((block) => block.text).join('\n');
}
export function scenarioMetadataFromToolRun(binding, event) {
    const message = event.data?.message;
    if (event.type !== 'tool/result' || !message || message.isError || event.data.error !== undefined)
        return undefined;
    const text = contentText(message);
    if (!text)
        return undefined;
    const envelope = JSON.parse(text);
    if (!envelope || typeof envelope !== 'object' || typeof envelope.success !== 'boolean') {
        throw new Error('existing API scenario returned an invalid result envelope');
    }
    const nested = 'result' in envelope ? envelope.result : envelope;
    const payload = typeof nested === 'string' ? JSON.parse(nested) : nested;
    const data = payload?.data;
    if (!data || !Array.isArray(data.step_results)) {
        throw new Error('existing API scenario omitted its run and step results');
    }
    // The original response carries run_id, not a second scenario_id. Provenance
    // comes from the pre-authorized tool-call arguments correlated by callId.
    const status = data.status === 'completed' || payload.success && data.passed_steps === data.total_steps
        ? 'completed' : 'failed';
    return runMetadataSchema.parse({
        schema: API_SCENARIO_RUN_SCHEMA, scenarioId: binding.scenarioId,
        projectId: binding.projectId, runId: data.run_id, identifier: data.identifier,
        status, totalSteps: data.total_steps, passedSteps: data.passed_steps,
        failedSteps: data.failed_steps, durationMs: data.duration_ms,
        steps: data.step_results.map((step) => ({
            order: step.step_order, status: step.status, durationMs: step.duration_ms,
            errorMessage: step.error_message ?? null,
        })),
        toolCallId: message.toolCallId,
    });
}
const selectedCallSchema = z.strictObject({
    toolCallId: z.string().min(1).max(256), scenarioId: uuid, projectId: uuid,
});
/** A pure tool/call -> tool/result fold; no closure state or side entrances. */
export function registerScenarioProjection(ctx, input) {
    const bindings = Array.isArray(input) ? input : [input];
    if (new Set(bindings.map(binding => binding.scenarioId)).size !== bindings.length) {
        throw new Error('duplicate scenario binding');
    }
    const registry = ctx.get('sessionProjections', false);
    if (registry === undefined)
        throw new Error('native API scenario projection registry is unavailable');
    return registry.register({
        key: API_SCENARIO_PROJECTION, stateVersion: 1, init: () => ({ runs: [], selectedCalls: [] }),
        stateSchema: z.object({ runs: z.array(runMetadataSchema), selectedCalls: z.array(selectedCallSchema) }),
        apply: (state, event) => {
            if (event.type === 'tool/call') {
                if (event.data.name !== SCENARIO_TOOL_NAME || typeof event.data.callId !== 'string')
                    return state;
                try {
                    const args = typeof event.data.arguments === 'string' ? JSON.parse(event.data.arguments) : event.data.arguments;
                    const selected = bindings.find(binding => binding.scenarioId === args?.scenario_id);
                    if (selected === undefined)
                        return state;
                    return { ...state, selectedCalls: [...state.selectedCalls, {
                                toolCallId: event.data.callId, scenarioId: selected.scenarioId, projectId: selected.projectId,
                            }] };
                }
                catch {
                    return state;
                }
            }
            if (event.type !== 'tool/result')
                return state;
            const message = event.data.message;
            const selected = state.selectedCalls.find(call => call.toolCallId === message?.toolCallId);
            if (selected === undefined)
                return state;
            const metadata = scenarioMetadataFromToolRun(selected, event);
            return metadata === undefined ? state : { ...state, runs: [...state.runs, metadata] };
        },
        wire: {
            viewSchema: z.object({ runs: z.array(runMetadataSchema) }),
            view: (state) => ({ runs: state.runs }),
        },
    });
}
//# sourceMappingURL=scenario.js.map