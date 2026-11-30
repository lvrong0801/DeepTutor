import { domainEnvelopeWithVersionSchema } from './contracts.ts';
import type { TestcaseDomainEnvelope } from './contracts.ts';
import type { TestcaseReplayPort } from './ports.ts';
import type { SessionRuntimeBinding } from './contracts.ts';
export interface BridgeTransportOptions {
    readonly endpoint: string;
    readonly requestTimeoutMs: number;
    readonly authorization: string;
    readonly fetch: typeof fetch;
    readonly onFailure: (message: string) => void;
}
/** An HTTP response is an ack only after its exact, bounded JSON envelope is validated. */
export declare class HttpBridgeTransport {
    #private;
    constructor(options: BridgeTransportOptions);
    deliver(envelope: TestcaseDomainEnvelope, signal: AbortSignal): Promise<void>;
}
export interface BridgeCursor {
    readonly state: 'live' | 'reconciliation_required' | 'stopped';
    /** Latest accepted domain Session seq; the next domain seq need not be contiguous. */
    readonly latestObservedSeq: number;
    /** Last contiguously acked domain envelope. Negative one is an empty watermark. */
    readonly ackSeq: number;
    readonly nextOffset: number;
    readonly buffered: number;
}
export interface PersistedBridgeTail {
    readonly nextOffset: number;
    readonly envelopes: readonly TestcaseDomainEnvelope[];
    /** Last domain seq extracted from persisted events; not a Host acknowledgement. */
    readonly lastObservedSeq: number;
}
/** Host-owned persisted-tail reader. It never rewrites Session logs or fabricates acks. */
export declare function readPersistedBridgeTail(handle: TestcaseReplayPort, offset?: number, limit?: number): Promise<PersistedBridgeTail>;
/**
 * Per-Agent live tail. A failed send, overflow, or sequence gap stops the pump.
 * Host reconciliation then reads the persisted prefix from `nextOffset`; this
 * queue never silently replays an unknown history or treats delivery as durable.
 */
export declare class SerialBridgeQueue {
    #private;
    constructor(session: {
        readonly sessionId: string;
        readonly initialOffset: number;
    }, binding: SessionRuntimeBinding, options: {
        queueLimit: number;
        send: (envelope: TestcaseDomainEnvelope, signal: AbortSignal) => Promise<void>;
        onFailure: (message: string) => void;
    });
    get cursor(): BridgeCursor;
    observe(event: TestcaseDomainEnvelope | Error): void;
    /** Stop admissions, give in-flight delivery a bounded drain, then cancel it. */
    dispose(drainTimeoutMs?: number): Promise<BridgeCursor>;
}
export declare const BRIDGE_CONTRACT: Readonly<{
    protocol: "testlab.domain.v1";
    projectionKey: "testcase";
    stateVersion: 1;
}>;
export { domainEnvelopeWithVersionSchema };
//# sourceMappingURL=bridge.d.ts.map