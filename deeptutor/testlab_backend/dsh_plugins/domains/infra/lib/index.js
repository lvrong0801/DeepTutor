import { readFileSync } from 'node:fs';
import z from '@deepseek-ai/schemastery';
import { parseInfraBinding } from "./contracts.js";
import { authorizeSqlArguments, registerInfraSqlProjection, SQL_TOOL_NAME } from "./runtime.js";
export const name = 'testlab-domain-infra';
export const inject = ['tools', 'sessionProjections'];
export const Config = z.object({ configFile: z.string().required() });
export async function apply(ctx, config) {
    const binding = parseInfraBinding(JSON.parse(readFileSync(config.configFile, 'utf8')));
    let dispose;
    const guards = new Map();
    try {
        dispose = await registerInfraSqlProjection(ctx, binding);
        ctx.on('agent/created', ({ agent }) => {
            if (agent.session.id !== binding.sessionId || guards.has(agent))
                return;
            guards.set(agent, agent.ctx.on('tools/pre-execute', async (exec, next) => {
                if (exec.agent?.session.id !== binding.sessionId || exec.name !== SQL_TOOL_NAME)
                    return next();
                if (authorizeSqlArguments(binding, exec.arguments))
                    return next();
                return { kind: 'deny', reason: 'Only a bound project/target and a bounded read-only SQL query are permitted' };
            }));
            return undefined;
        });
        ctx.on('agent/disposed', ({ agent }) => { guards.get(agent)?.(); guards.delete(agent); });
        ctx.effect(() => async () => {
            for (const disposeGuard of guards.values())
                disposeGuard();
            guards.clear();
            if (dispose !== undefined)
                await dispose();
        }, 'testlab-domain-infra.close');
    }
    catch (error) {
        if (dispose !== undefined)
            await dispose();
        throw error;
    }
}
export default { name, inject, Config, apply };
export * from "./contracts.js";
export { authorizeSqlArguments, metadataFromSqlResult, registerInfraSqlProjection } from "./runtime.js";
//# sourceMappingURL=index.js.map