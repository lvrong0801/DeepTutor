import type { SessionEvent } from '@deepseek-ai/dsh-session';
import type { ToolRunContext } from '@deepseek-ai/dsh-tools';
import type { Context } from '@deepseek-ai/cordis';
import { type ApiProjectionState, type ApiRequestResult, type ApiRuntimeBinding, type ApiTarget } from './contracts.ts';
/** Inputs cannot change ownership, target permissions or filesystem scope. */
export declare function authorizeRequest(binding: ApiRuntimeBinding, raw: unknown, exec: ToolRunContext): {
    method: string;
    url: URL;
    headers: Record<string, string>;
    body?: string;
    target: ApiTarget;
};
export declare class ApiExecutionRuntime {
    #private;
    readonly binding: ApiRuntimeBinding;
    readonly projection: (state: ApiProjectionState | undefined, event: SessionEvent) => ApiProjectionState;
    constructor(binding: ApiRuntimeBinding);
    execute(binding: ApiRuntimeBinding, raw: unknown, exec: ToolRunContext): Promise<ApiRequestResult>;
    get state(): ApiProjectionState;
    get auditWriteCount(): number;
    close(): Promise<void>;
}
export declare function projectionOf(runtime: ApiExecutionRuntime): (state: ApiProjectionState | undefined, event: SessionEvent) => ApiProjectionState;
export declare function registerProjectionOfApi(ctx: Context, runtime: ApiExecutionRuntime): Promise<() => Promise<void>>;
export declare function currentApiProjection(runtime: ApiExecutionRuntime): ApiProjectionState;
//# sourceMappingURL=runtime.d.ts.map