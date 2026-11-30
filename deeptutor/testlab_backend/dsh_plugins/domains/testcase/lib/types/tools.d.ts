import type { ToolDefinition } from '@deepseek-ai/dsh-tools';
import type { SessionBindingRegistry } from './runtime.ts';
import type { TestcaseProviderClient } from './provider-client.ts';
interface ToolTransport {
    readonly bindings: SessionBindingRegistry;
    readonly provider: TestcaseProviderClient;
    readonly now: () => string;
}
export declare function createTestcaseTools(transport: ToolTransport): ToolDefinition[];
export declare function asTurnArgumentsError(error: unknown): never;
export {};
//# sourceMappingURL=tools.d.ts.map