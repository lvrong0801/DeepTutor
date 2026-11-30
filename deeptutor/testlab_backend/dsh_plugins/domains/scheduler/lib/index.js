import { readFileSync } from 'node:fs';
import z from '@deepseek-ai/schemastery';
import { parseSchedulerBinding } from "./contracts.js";
import { authorizeTaskArguments, registerSchedulerProjection, TASK_TOOL_NAME } from "./runtime.js";
export const name = 'testlab-domain-scheduler';
export const inject = ['tools', 'sessionProjections'];
export const Config = z.object({ configFile: z.string().required() });
export async function apply(ctx, config) {
    const binding = parseSchedulerBinding(JSON.parse(readFileSync(config.configFile, 'utf8')));
    let dispose;
    const guards = new Map();
    try {
        dispose = await registerSchedulerProjection(ctx, binding);
        ctx.on('agent/created', ({ agent }) => {
            if (agent.session.id !== binding.sessionId || guards.has(agent))
                return;
            guards.set(agent, agent.ctx.on('tools/pre-execute', async (exec, next) => {
                if (exec.agent?.session.id !== binding.sessionId || exec.name !== TASK_TOOL_NAME)
                    return next();
                if (authorizeTaskArguments(binding, exec.arguments))
                    return next();
                return { kind: 'deny', reason: 'Only the bound project and ScheduledTask can be triggered' };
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
        }, 'testlab-domain-scheduler.close');
    }
    catch (error) {
        if (dispose !== undefined)
            await dispose();
        throw error;
    }
}
export default { name, inject, Config, apply };
export * from "./contracts.js";
export { authorizeTaskArguments, metadataFromTaskTrigger, registerSchedulerProjection } from "./runtime.js";
//# sourceMappingURL=index.js.map