import type { Context } from '@deepseek-ai/cordis';
import type { SessionEvent } from '@deepseek-ai/dsh-session';
import { type InfraBinding, type InfraQueryResult } from './contracts.ts';
export declare const SQL_TOOL_NAME = "mcp__testlab_infra__run_sql_query";
export declare const SQL_PROJECTION_KEY = "infra-sql-results";
/** No SQL execution here. This restricts only calls to the original MCP tool. */
export declare function authorizeSqlArguments(binding: InfraBinding, value: unknown): boolean;
export declare function metadataFromSqlResult(binding: InfraBinding, event: SessionEvent): InfraQueryResult | undefined;
export declare function registerInfraSqlProjection(ctx: Context, binding: InfraBinding): any;
//# sourceMappingURL=runtime.d.ts.map