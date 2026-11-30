import type { Context } from '@deepseek-ai/cordis';
import z from '@deepseek-ai/schemastery';
export declare const name = "testlab-domain-android";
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
export { AndroidExecutionRuntime } from './runtime.ts';
export * from './contracts.ts';
export { authorizeScriptArguments, registerAndroidScriptProjection, scriptMetadataFromToolRun } from './script.ts';
export { authorizeScenarioArguments, registerAndroidScenarioProjection, scenarioMetadataFromToolRun } from './scenario.ts';
//# sourceMappingURL=index.d.ts.map