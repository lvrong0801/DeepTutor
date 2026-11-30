import type { SessionEvent } from '@deepseek-ai/dsh-session';
import type { ToolRunContext } from '@deepseek-ai/dsh-tools';
import type { Context } from '@deepseek-ai/cordis';
import { type AndroidBinding, type AndroidProjectionState, type AndroidCatalogMetadata } from './contracts.ts';
export declare class AndroidExecutionRuntime {
    #private;
    readonly binding: AndroidBinding;
    constructor(binding: AndroidBinding);
    readonly projection: (state: AndroidProjectionState | undefined, event: SessionEvent) => AndroidProjectionState;
    execute(binding: AndroidBinding, raw: unknown, exec: ToolRunContext): Promise<AndroidCatalogMetadata>;
    get state(): AndroidProjectionState;
    close(): Promise<void>;
}
export declare function registerAndroidProjection(ctx: Context, runtime: AndroidExecutionRuntime): Promise<() => Promise<void>>;
//# sourceMappingURL=runtime.d.ts.map