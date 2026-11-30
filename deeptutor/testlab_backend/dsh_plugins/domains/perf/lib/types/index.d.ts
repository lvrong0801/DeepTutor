import type { Context } from '@deepseek-ai/cordis';
import z from '@deepseek-ai/schemastery';
export declare const name = "testlab-domain-perf";
export declare const inject: string[];
export declare const Config: z<Schemastery.ObjectS<NoInfer<{
    configFile: z<string, string, "defined">;
}>>, Schemastery.ObjectT<NoInfer<{
    configFile: z<string, string, "defined">;
}>>, "plain">;
export declare function apply(ctx: Context, config: {
    configFile: string;
}): Promise<void>;
declare const _default: {
    name: string;
    inject: string[];
    Config: z<Schemastery.ObjectS<NoInfer<{
        configFile: z<string, string, "defined">;
    }>>, Schemastery.ObjectT<NoInfer<{
        configFile: z<string, string, "defined">;
    }>>, "plain">;
    apply: typeof apply;
};
export default _default;
export { PerfExecutionRuntime, guardedCap, guardedTiers } from './runtime.ts';
export * from './contracts.ts';
//# sourceMappingURL=index.d.ts.map