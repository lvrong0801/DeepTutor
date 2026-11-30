import type { Context } from '@deepseek-ai/cordis';
import type { SessionEvent } from '@deepseek-ai/dsh-session';
import type { ToolRunContext } from '@deepseek-ai/dsh-tools';
import { type PerfBinding, type PerfPlanMetadata, type PerfProjectionState } from './contracts.ts';
export declare function guardedCap(binding: PerfBinding): number;
export declare function guardedTiers(binding: PerfBinding): PerfPlanMetadata['tiers'];
export declare class PerfExecutionRuntime {
    #private;
    readonly binding: PerfBinding;
    readonly projection: (state: PerfProjectionState | undefined, event: SessionEvent) => PerfProjectionState;
    constructor(binding: PerfBinding);
    create(binding: PerfBinding, raw: unknown, exec: ToolRunContext): Promise<PerfPlanMetadata>;
    close(): Promise<void>;
}
export declare function parsePerfBindingFromClient(value: unknown): Readonly<PerfBinding>;
export declare function registerPerfProjection(ctx: Context, runtime: PerfExecutionRuntime): Promise<() => Promise<void>>;
//# sourceMappingURL=runtime.d.ts.map