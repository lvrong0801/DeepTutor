import type { Context } from '@deepseek-ai/cordis';
import type { SessionRuntimeBinding } from './contracts.ts';
export declare class SessionBindingRegistry {
    #private;
    register(binding: SessionRuntimeBinding, protocol: string, signal?: AbortSignal): void;
    get(protocol: string, sessionId: string, callId: string): SessionRuntimeBinding;
    clear(): void;
    remove(sessionId: string): void;
}
export declare function warn(ctx: Pick<Context, 'logger'>, message: string): void;
//# sourceMappingURL=runtime.d.ts.map