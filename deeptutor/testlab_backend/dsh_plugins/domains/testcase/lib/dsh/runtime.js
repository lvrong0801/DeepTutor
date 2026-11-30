import { Context } from '@deepseek-ai/cordis';
import { scopeOf } from '@deepseek-ai/dsh-scope';
import { domainBindingSchema } from "../contracts.js";
import { TESTCASE_PERSONA, TESTCASE_SKILL_CONTENT } from "../prompt.js";
import { createTestcaseTools } from "./tools.js";
import { TestcaseProviderClient } from "../provider-client.js";
import { SessionBindingRegistry, warn } from "../runtime.js";
import { createTestcaseEventSource } from "./queue-source.js";
import { registerTestcaseProjection, restoreTestcaseProjection } from "./projection-registry.js";
import { HttpBridgeTransport, SerialBridgeQueue } from "../bridge.js";
export { registerTestcaseProjection, restoreTestcaseProjection } from "./projection-registry.js";
export { readPersistedBridgeTail } from "./persistence.js";
export { bindTestcaseReplay, committedToolResult, executionIdentity } from "./events.js";
export const name = 'testlab-domain-testcase';
export const inject = ['agents', 'tools', 'systemPrompt', 'sessionProjections', 'skills'];
export function validateDomainBinding(value) {
    const runtimeExtensions = value;
    const publicConfig = typeof value === 'object' && value !== null
        ? Object.fromEntries(Object.entries(value).filter(([key]) => ['bindings', 'provider', 'bridge'].includes(key)))
        : value;
    const validated = domainBindingSchema.safeParse(publicConfig);
    if (!validated.success)
        throw new Error('testcase domain Host binding is invalid');
    const ids = validated.data.bindings.flatMap(binding => binding.sessionIds);
    if (new Set(ids).size !== ids.length)
        throw new Error('testcase domain contains duplicate Session bindings');
    if (runtimeExtensions.authorize !== undefined && typeof runtimeExtensions.authorize !== 'function')
        throw new TypeError('testcase authorize must be a function');
    if (runtimeExtensions.fetch !== undefined && typeof runtimeExtensions.fetch !== 'function')
        throw new TypeError('testcase fetch must be a function');
    if (runtimeExtensions.bridgeAuthorization !== undefined && typeof runtimeExtensions.bridgeAuthorization !== 'string')
        throw new TypeError('testcase bridgeAuthorization must be a string');
    return {
        ...validated.data,
        ...(runtimeExtensions.authorize === undefined ? {} : { authorize: runtimeExtensions.authorize }),
        ...(runtimeExtensions.fetch === undefined ? {} : { fetch: runtimeExtensions.fetch }),
        ...(runtimeExtensions.bridgeAuthorization === undefined ? {} : { bridgeAuthorization: runtimeExtensions.bridgeAuthorization }),
    };
}
/** Engine-only AgentScope composition. Only native Agent Tokens own domain capabilities. */
export async function apply(ctx, rawConfig) {
    if (rawConfig === undefined)
        throw new TypeError('testcase domain configuration is required');
    const config = validateDomainBinding(rawConfig);
    const registry = new SessionBindingRegistry();
    const fetcher = config.fetch ?? fetch;
    const provider = new TestcaseProviderClient({
        endpoint: config.provider.endpoint, requestTimeoutMs: config.provider.requestTimeoutMs,
        reconciliationTimeoutMs: config.provider.reconciliationTimeoutMs,
        authorize: async (operation) => {
            if (config.authorize === undefined)
                throw new Error('testcase Provider grant provider is not mounted');
            return config.authorize(operation);
        }, fetch: fetcher,
    });
    const projection = registerTestcaseProjection(ctx);
    const bindings = new Map(config.bindings.map(binding => [binding.metadata.sessionId, binding]));
    const bridgeTransport = config.bridge === undefined ? undefined : new HttpBridgeTransport({
        endpoint: config.bridge.endpoint, requestTimeoutMs: config.bridge.requestTimeoutMs,
        authorization: config.bridgeAuthorization ?? '', fetch: fetcher,
        onFailure: message => { warn(ctx, message); },
    });
    const compositions = new Map();
    const composeAgent = ({ agent, source, signal }) => {
        const binding = bindings.get(agent.session.id);
        if (binding === undefined)
            return undefined;
        const previous = compositions.get(agent);
        if (previous !== undefined)
            return previous.composing.then(() => undefined);
        if (scopeOf(agent.ctx) !== agent)
            throw new Error('testcase Agent scope carrier is unavailable');
        const registrations = [];
        let queue;
        let removeSessionListener;
        let disposed = false;
        let disposal;
        let settleComposition = () => { };
        let resolveComposition = () => { };
        let rejectComposition = () => { };
        const settled = new Promise(resolve => { settleComposition = resolve; });
        const composing = new Promise((resolve, reject) => {
            resolveComposition = resolve;
            rejectComposition = reject;
        });
        const release = async (disposer) => {
            try {
                await disposer();
            }
            catch (error) {
                // Every owned registration is released even if another cleanup fails.
                // Rollback keeps the original composition failure authoritative.
                warn(ctx, `Testcase lifecycle cleanup failed: ${error instanceof Error ? error.message : String(error)}`);
            }
        };
        const dispose = () => disposal ??= (async () => {
            // Deny late registrations before waiting for the in-flight setup to settle.
            // The setup's finally settles this promise before awaiting this disposer.
            disposed = true;
            await settled;
            registry.remove(agent.session.id);
            await release(() => { removeSessionListener?.(); });
            if (queue !== undefined)
                await release(() => queue.dispose());
            for (const disposer of registrations.splice(0).reverse())
                await release(disposer);
            if (compositions.get(agent) === composition)
                compositions.delete(agent);
        })();
        const composition = { composing, dispose };
        // Publish a placeholder synchronously: reentrant and concurrent creation
        // notifications must share this exact transaction, even before its first await.
        compositions.set(agent, composition);
        void (async () => {
            let failure;
            try {
                if (disposed || signal?.aborted)
                    throw new Error('testcase runtime binding creation cancelled');
                registry.register(binding.metadata, 'testlab.runtime.v1', signal);
                // Session.seq is the next native event offset. Projection history is
                // not a Host ack watermark; Host reconciliation owns this run's prefix.
                const initialOffset = agent.session.seq;
                if (source === 'resume' && initialOffset !== 0) {
                    warn(ctx, 'Testcase live Bridge starts after durable history; Host reconciliation owns the persisted prefix');
                }
                queue = bridgeTransport === undefined ? undefined : new SerialBridgeQueue({
                    sessionId: agent.session.id, initialOffset,
                }, binding.metadata, {
                    queueLimit: config.bridge.queueLimit,
                    onFailure: message => { warn(ctx, message); },
                    send: async (envelope, abortSignal) => { await bridgeTransport.deliver(envelope, abortSignal); },
                });
                if (queue !== undefined) {
                    removeSessionListener = createTestcaseEventSource(agent.ctx, agent, binding.metadata, queue);
                }
                const tools = createTestcaseTools({ bindings: registry, provider, now: () => new Date().toISOString() });
                const register = (registerCapability) => {
                    if (disposed || signal?.aborted)
                        throw new Error('testcase Agent composition was disposed during setup');
                    const disposer = registerCapability();
                    registrations.push(disposer);
                    if (disposed || signal?.aborted)
                        throw new Error('testcase Agent composition was disposed during setup');
                };
                // Registrations use the actual Agent scope context, not a parallel
                // fiber with the same opaque key. Explicit disposers let domain-only
                // unload remove our entries without disposing AgentLoop's scope.
                register(() => agent.ctx.systemPrompt.section({
                    name: 'deployment:persona-prefix', order: 0, text: TESTCASE_PERSONA,
                }));
                for (const tool of tools)
                    register(() => agent.ctx.tools.register(tool));
                // AgentLoop's base scope does not declare optional SkillRegistry access.
                // A public injection fiber inherits its existing Agent key; retain its
                // disposer for domain-only unload rather than disposing the Agent itself.
                const skillFiber = agent.ctx.inject(['skills'], scoped => {
                    if (disposed || signal?.aborted)
                        throw new Error('testcase Agent composition was disposed during setup');
                    scoped.skills.register({
                        name: 'testcase-design',
                        description: 'Design a complete single TestCase and save it only with explicit user instruction.',
                        whenToUse: 'When drafting, reading, creating or explicitly updating one TestCase. Not for batch generation or running tests.',
                        content: TESTCASE_SKILL_CONTENT, source: 'runtime', provider: name,
                    });
                });
                registrations.push(skillFiber.dispose);
                await skillFiber;
                if (disposed || signal?.aborted)
                    throw new Error('testcase Agent composition was disposed during setup');
                const actualSkills = await ctx.skills.list({ scope: agent });
                if (disposed || signal?.aborted)
                    throw new Error('testcase Agent composition was disposed during setup');
                const ownedSkills = actualSkills.filter(skill => skill.name === 'testcase-design' && skill.provider === name);
                if (ownedSkills.length !== 1 || actualSkills.filter(skill => skill.name === 'testcase-design')[0]?.provider !== name) {
                    throw new Error('testcase-design skill must have a unique winning runtime definition');
                }
                for (const tool of tools) {
                    if (ctx.tools.get(tool.name, agent) === undefined)
                        throw new Error(`testcase tool ${tool.name} failed Agent scope registration`);
                }
                if (projection.stateOf(agent.session)?.schema !== 'testcase/chat-turn.v1') {
                    throw new Error('testcase projection failed activation');
                }
            }
            catch (error) {
                failure = error;
            }
            finally {
                // Break the composition -> dispose -> settled wait cycle explicitly.
                settleComposition();
            }
            if (failure !== undefined) {
                await dispose();
                rejectComposition(failure);
            }
            else {
                resolveComposition();
            }
        })().catch(rejectComposition);
        return composing.then(() => undefined);
    };
    ctx.effect(() => async () => {
        registry.clear();
        for (const composition of [...compositions.values()])
            await composition.dispose();
    }, 'testcase-agent-domains');
    ctx.on('agent/disposed', ({ agent }) => {
        void compositions.get(agent)?.dispose();
    });
    ctx.on('agent/created', composeAgent);
}
export async function readTestcaseSession(ctx, binding) {
    const persistence = ctx.get('sessionPersistence');
    if (persistence === undefined)
        throw new Error('Session persistence is required for replay');
    const handle = await persistence.open(binding.sessionId, 'read');
    try {
        return (await restoreTestcaseProjection(ctx, handle, binding)).state;
    }
    finally {
        await handle.close();
    }
}
//# sourceMappingURL=runtime.js.map