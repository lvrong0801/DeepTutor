import { readFileSync } from 'node:fs';
import { defineTool } from '@deepseek-ai/dsh-tools';
import z from '@deepseek-ai/schemastery';
import { ApiExecutionRuntime, registerProjectionOfApi } from "./runtime.js";
import { parseRuntimeBinding, requestResultSchema } from "./contracts.js";
import { boundScenarioForArguments, registerScenarioProjection, SCENARIO_TOOL_NAME } from "./scenario.js";
export const name = 'testlab-domain-api';
export const inject = ['tools', 'sessionProjections'];
export const Config = z.object({ configFile: z.string().required() });
export async function apply(ctx, config) {
    const runtime = new ApiExecutionRuntime(parseRuntimeBinding(JSON.parse(readFileSync(config.configFile, 'utf8'))));
    let disposeProjection;
    let disposeScenarioProjection;
    try {
        disposeProjection = await registerProjectionOfApi(ctx, runtime);
        for (const scenario of runtime.binding.scenarios) {
            if (scenario.projectId !== runtime.binding.projectId)
                throw new Error('scenario and Agent project binding differ');
        }
        if (runtime.binding.scenarios.length > 0) {
            disposeScenarioProjection = await registerScenarioProjection(ctx, runtime.binding.scenarios.map(scenario => ({
                schema: 'api/scenario-run.v1', projectId: runtime.binding.projectId, scenarioId: scenario.scenarioId,
            })));
        }
        const disposers = new Map();
        ctx.on('agent/created', ({ agent }) => {
            if (agent.session.id !== runtime.binding.sessionId || disposers.has(agent))
                return;
            const disposeHttp = agent.ctx.tools.register(defineTool({
                name: 'testlab_api_http_request',
                description: 'Execute one HTTP request only against the Host-authorized API origin, method and path. No arbitrary target or credential override. Returns the actual bounded response and native API projection metadata.',
                parameters: {
                    method: { type: 'string', required: true, description: 'HTTP method authorized by the Host binding.' },
                    url: { type: 'string', required: true, description: 'Absolute URL inside the Host-authorized target.' },
                    headers: { type: 'object', additionalProperties: true, description: 'Optional Accept, Content-Type, Idempotency-Key or X-Request-Id string values. No credentials or arbitrary headers.' },
                    body: { type: 'json', description: 'Optional JSON body for POST, PUT or PATCH only.' },
                },
                output: {
                    schema: { type: 'object', additionalProperties: true },
                    render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
                    presentationMeta: (_args, value) => requestResultSchema.parse(value),
                },
                execute: (args, exec) => runtime.execute(runtime.binding, args, exec),
                presentCall: () => ({ card: 'generic', title: 'Run bound API request', kind: 'read' }),
            }));
            const disposeScenarioGuard = agent.ctx.on('tools/pre-execute', async (exec, next) => {
                if (exec.agent?.session.id !== runtime.binding.sessionId || exec.name !== SCENARIO_TOOL_NAME)
                    return next();
                if (boundScenarioForArguments(exec.arguments, runtime.binding) !== undefined)
                    return next();
                return { kind: 'deny', reason: 'API scenario, variables or base URL is outside this run\'s trusted binding' };
            });
            disposers.set(agent, () => { disposeScenarioGuard(); disposeHttp(); });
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
            if (disposeProjection !== undefined)
                await disposeProjection();
            await runtime.close();
        }, 'testlab-domain-api.close');
    }
    catch (error) {
        void runtime.close().catch(closeError => {
            ctx.logger('testlab-domain-api').warn(`Rollback cleanup failed: ${String(closeError)}`);
        });
        if (disposeScenarioProjection !== undefined)
            await disposeScenarioProjection();
        if (disposeProjection !== undefined)
            await disposeProjection();
        throw error;
    }
}
export default { name, inject, Config, apply };
export { ApiExecutionRuntime, authorizeRequest } from "./runtime.js";
export * from "./contracts.js";
export { registerScenarioProjection, scenarioMetadataFromToolRun } from "./scenario.js";
//# sourceMappingURL=index.js.map