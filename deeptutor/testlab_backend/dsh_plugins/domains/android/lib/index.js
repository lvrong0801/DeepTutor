import { readFileSync } from 'node:fs';
import { defineTool } from '@deepseek-ai/dsh-tools';
import z from '@deepseek-ai/schemastery';
import { AndroidExecutionRuntime, registerAndroidProjection } from "./runtime.js";
import { catalogMetadataSchema, parseAndroidBinding } from "./contracts.js";
import { authorizeScriptArguments, registerAndroidScriptProjection, SCRIPT_TOOL_NAME } from "./script.js";
import { authorizeScenarioArguments, registerAndroidScenarioProjection, SCENARIO_TOOL_NAME } from "./scenario.js";
export const name = 'testlab-domain-android';
export const inject = ['tools', 'sessionProjections'];
export const Config = z.object({ configFile: z.string().required() });
export async function apply(ctx, config) {
    const runtime = new AndroidExecutionRuntime(parseAndroidBinding(JSON.parse(readFileSync(config.configFile, 'utf8'))));
    let disposeProjection;
    let disposeScriptProjection;
    let disposeScenarioProjection;
    try {
        disposeProjection = await registerAndroidProjection(ctx, runtime);
        if (runtime.binding.scriptWorkspace !== undefined) {
            disposeScriptProjection = await registerAndroidScriptProjection(ctx, runtime.binding);
        }
        if (runtime.binding.scenarioIds.length) {
            disposeScenarioProjection = await registerAndroidScenarioProjection(ctx, runtime.binding);
        }
        const disposers = new Map();
        ctx.on('agent/created', ({ agent }) => {
            if (agent.session.id !== runtime.binding.sessionId || disposers.has(agent))
                return;
            const disposeCatalog = agent.ctx.tools.register(defineTool({
                name: 'testlab_android_list_devices',
                description: 'List only Android devices explicitly authorized for this Agent Session. Uses the configured adb binary, never arbitrary shell commands or device ids.',
                parameters: {
                    device_id: { type: 'string', description: 'Optional simple id from the Host-authorized device list. No shell syntax or raw arguments.' },
                },
                output: {
                    schema: { type: 'object', additionalProperties: true },
                    render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
                    presentationMeta: (_args, value) => catalogMetadataSchema.parse(value),
                },
                execute: (args, exec) => runtime.execute(runtime.binding, args, exec),
                presentCall: () => ({ card: 'generic', title: 'List authorized Android devices', kind: 'read' }),
            }));
            const disposeScriptGuard = agent.ctx.on('tools/pre-execute', async (exec, next) => {
                if (exec.agent?.session.id !== runtime.binding.sessionId)
                    return next();
                if (exec.name === SCENARIO_TOOL_NAME) {
                    if (authorizeScenarioArguments(runtime.binding, exec.arguments))
                        return next();
                    return { kind: 'deny', reason: 'Only the Host-authorized project, scenario, device and timeout may execute' };
                }
                if (exec.name !== SCRIPT_TOOL_NAME)
                    return next();
                if (runtime.binding.scenarioIds.length)
                    return { kind: 'deny', reason: 'A scenario-bound run must use its authorized AndroidTestRun, not an arbitrary local path' };
                if (authorizeScriptArguments(runtime.binding, exec.arguments))
                    return next();
                return { kind: 'deny', reason: 'Android script, project, workspace or device is outside its trusted binding' };
            });
            disposers.set(agent, () => { disposeScriptGuard(); disposeCatalog(); });
        });
        ctx.on('agent/disposed', ({ agent }) => {
            disposers.get(agent)?.();
            disposers.delete(agent);
        });
        ctx.effect(() => async () => {
            for (const dispose of disposers.values())
                dispose();
            disposers.clear();
            if (disposeScenarioProjection !== undefined)
                await disposeScenarioProjection();
            if (disposeScriptProjection !== undefined)
                await disposeScriptProjection();
            if (disposeProjection !== undefined)
                await disposeProjection();
            await runtime.close();
        }, 'testlab-domain-android.close');
    }
    catch (error) {
        void runtime.close().catch(closeError => ctx.logger('testlab-domain-android').warn(`Rollback failed: ${String(closeError)}`));
        if (disposeScenarioProjection !== undefined)
            await disposeScenarioProjection();
        if (disposeScriptProjection !== undefined)
            await disposeScriptProjection();
        if (disposeProjection !== undefined)
            await disposeProjection();
        throw error;
    }
}
export default { name, inject, Config, apply };
export { AndroidExecutionRuntime } from "./runtime.js";
export * from "./contracts.js";
export { authorizeScriptArguments, registerAndroidScriptProjection, scriptMetadataFromToolRun } from "./script.js";
export { authorizeScenarioArguments, registerAndroidScenarioProjection, scenarioMetadataFromToolRun } from "./scenario.js";
//# sourceMappingURL=index.js.map