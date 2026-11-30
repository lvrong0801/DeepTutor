import type { ToolDefinition } from '@deepseek-ai/dsh-tools';
import type { SessionBindingRegistry } from '../runtime.ts';
import type { TestcaseProviderPort } from '../ports.ts';
interface ToolTransport {
    readonly bindings: SessionBindingRegistry;
    readonly provider: TestcaseProviderPort;
    readonly now: () => string;
}
export declare function createTestcaseTools(transport: ToolTransport): ToolDefinition[];
export declare function asTurnArgumentsError(error: unknown): never;
export {};
//# sourceMappingURL=tools.d.ts.map