import { DOMAIN_PROTOCOL, PROJECTION_KEY, PROJECTION_VERSION, domainAckSchema, domainEnvelopeWithVersionSchema } from "./contracts.js";
function localEndpoint(value) {
    const url = new URL(value);
    if (url.protocol !== 'https:' && !(url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname))) {
        throw new TypeError('Bridge endpoint must use HTTPS or loopback HTTP');
    }
    if (url.username || url.password || url.search || url.hash)
        throw new TypeError('Bridge endpoint cannot contain credentials, query or fragment');
    return url;
}
/** An HTTP response is an ack only after its exact, bounded JSON envelope is validated. */
export class HttpBridgeTransport {
    #options;
    #endpoint;
    constructor(options) {
        this.#options = options;
        this.#endpoint = localEndpoint(options.endpoint).toString().replace(/\/$/, '');
        if (!/^Bearer [A-Za-z0-9._~+/=-]{16,4096}$/.test(options.authorization))
            throw new TypeError('Bridge bearer must be bounded and run-scoped');
    }
    async deliver(envelope, signal) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(new Error('bridge timeout')), this.#options.requestTimeoutMs);
        const abort = () => { controller.abort(signal.reason); };
        signal.addEventListener('abort', abort, { once: true });
        if (signal.aborted)
            abort();
        try {
            const body = JSON.stringify(envelope);
            if (body.length > 1_048_576)
                throw new Error('Bridge payload exceeds one megabyte');
            const response = await this.#options.fetch(`${this.#endpoint}/v1/domain-events`, {
                method: 'POST', body, headers: { 'Content-Type': 'application/json', Authorization: this.#options.authorization },
                signal: controller.signal, redirect: 'error',
            });
            if (!response.ok)
                throw new Error(`Bridge delivery rejected with status ${response.status}`);
            const contentLength = response.headers.get('Content-Length');
            if (contentLength !== null && Number(contentLength) > 65_536)
                throw new Error('Bridge acknowledgement exceeds the size limit');
            const contentType = response.headers.get('Content-Type') ?? '';
            if (!/^application\/json(?:\s*;|\s*$)/i.test(contentType))
                throw new Error('Bridge acknowledgement is not JSON');
            const text = await response.text();
            if (text.length > 65_536)
                throw new Error('Bridge acknowledgement exceeds the size limit');
            const ack = domainAckSchema.safeParse(JSON.parse(text));
            if (!ack.success || ack.data.runId !== envelope.runId || ack.data.sessionId !== envelope.sessionId || ack.data.seq !== envelope.seq) {
                throw new Error('Bridge acknowledgement does not match the envelope');
            }
        }
        catch {
            this.#options.onFailure('Bridge transport or acknowledgement failed');
            throw new Error('Bridge delivery was not acknowledged');
        }
        finally {
            clearTimeout(timer);
            signal.removeEventListener('abort', abort);
        }
    }
}
/** Host-owned persisted-tail reader. It never rewrites Session logs or fabricates acks. */
export async function readPersistedBridgeTail(handle, offset = 0, limit = 1024) {
    if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(limit) || limit < 1 || limit > 1024) {
        throw new TypeError('Bridge persistence read requires a bounded non-negative range');
    }
    const { events } = await handle.read(offset, limit);
    const envelopes = [];
    let nextOffset = offset;
    let lastObservedSeq = -1;
    for (const event of events) {
        if (event.seq !== nextOffset)
            throw new Error('Bridge persisted tail is not contiguous');
        const meta = event.envelope;
        if (meta !== undefined) {
            if (meta.seq !== event.seq)
                throw new Error('Bridge persisted observation has inconsistent attribution');
            envelopes.push(meta);
            lastObservedSeq = event.seq;
        }
        nextOffset += 1;
    }
    return { nextOffset, envelopes, lastObservedSeq };
}
/**
 * Per-Agent live tail. A failed send, overflow, or sequence gap stops the pump.
 * Host reconciliation then reads the persisted prefix from `nextOffset`; this
 * queue never silently replays an unknown history or treats delivery as durable.
 */
export class SerialBridgeQueue {
    #sessionId;
    #binding;
    #limit;
    #send;
    #onFailure;
    #queue = [];
    #abort = new AbortController();
    #nextOffset;
    #running;
    #sending = false;
    #draining = false;
    #drainTimeout = 0;
    #drainTimer;
    #accepting = true;
    #healthy = true;
    #latestObservedSeq = -1;
    #ackSeq = -1;
    constructor(session, binding, options) {
        this.#sessionId = session.sessionId;
        this.#binding = binding;
        this.#limit = options.queueLimit;
        this.#send = options.send;
        this.#onFailure = options.onFailure;
        if (!Number.isSafeInteger(options.queueLimit) || options.queueLimit < 1)
            throw new TypeError('Bridge queue limit must be positive');
        if (!Number.isSafeInteger(session.initialOffset) || session.initialOffset < 0)
            throw new TypeError('Bridge initial Session offset must be non-negative');
        this.#nextOffset = session.initialOffset;
    }
    get cursor() {
        return {
            state: !this.#accepting ? 'stopped' : this.#healthy ? 'live' : 'reconciliation_required',
            latestObservedSeq: this.#latestObservedSeq, ackSeq: this.#ackSeq,
            nextOffset: this.#nextOffset, buffered: this.#queue.length,
        };
    }
    observe(event) {
        if (!this.#accepting)
            return;
        if (event instanceof Error) {
            this.#degrade(event.message);
            return;
        }
        const meta = event;
        if (meta.seq < this.#nextOffset)
            return;
        if (meta.runId !== this.#binding.runId || meta.sessionId !== this.#sessionId) {
            this.#degrade('Testcase bridge rejected an event outside its run or Session binding');
            return;
        }
        if (meta.data.testCase.project_id !== this.#binding.projectId) {
            this.#degrade('Testcase bridge rejected an event outside its project binding');
            return;
        }
        // Ordinary Session events are allowed between two testcase operations.
        // The domain order is a strictly increasing Session-seq subsequence, not a +1 sequence.
        if (meta.seq <= this.#latestObservedSeq || this.#queue.some(queued => queued.seq === meta.seq))
            return;
        if (!this.#healthy)
            return;
        if (this.#queue.length >= this.#limit) {
            this.#degrade('Testcase bridge queue overflow; read the persisted tail from nextOffset');
            return;
        }
        this.#queue.push(meta);
        this.#latestObservedSeq = meta.seq;
        this.#running ??= this.#pump();
    }
    #degrade(message) {
        this.#healthy = false;
        this.#onFailure(message);
    }
    async #pump() {
        try {
            while (this.#healthy && (this.#accepting || this.#draining)) {
                const envelope = this.#queue[0];
                if (envelope === undefined)
                    return;
                this.#sending = true;
                const send = Promise.resolve().then(() => this.#send(envelope, this.#abort.signal));
                // A transport that ignores cancellation must not hold process shutdown
                // or produce an unhandled late rejection after dispose() returns.
                void send.catch(() => undefined);
                const outcome = await Promise.race([
                    send.then(() => 'acked'),
                    this.#draining ? this.#deadline() : new Promise(() => { }),
                ]).finally(() => { this.#sending = false; });
                if (outcome === 'timeout' || (!this.#accepting && !this.#draining) || !this.#healthy)
                    return;
                // Only an exact Host ack removes an envelope or advances the cursor.
                this.#queue.shift();
                this.#ackSeq = envelope.seq;
            }
        }
        catch {
            this.#sending = false;
            this.#degrade('Testcase bridge is unacknowledged; delivery is deferred to Host reconciliation');
        }
        finally {
            this.#running = undefined;
            // Do not automatically restart a degraded queue. A live empty queue is
            // restarted by observe(), including an observation during the final await.
            if (this.#healthy && this.#accepting && this.#queue.length > 0)
                this.#running ??= this.#pump();
        }
    }
    #deadline() {
        if (this.#drainTimer !== undefined)
            clearTimeout(this.#drainTimer);
        return new Promise(resolve => {
            this.#drainTimer = setTimeout(resolve, this.#drainTimeout, 'timeout');
        });
    }
    /** Stop admissions, give in-flight delivery a bounded drain, then cancel it. */
    async dispose(drainTimeoutMs = 15_000) {
        if (!Number.isSafeInteger(drainTimeoutMs) || drainTimeoutMs < 0)
            throw new TypeError('Bridge drain timeout must be a non-negative integer');
        this.#accepting = false;
        this.#draining = this.#sending;
        this.#drainTimeout = drainTimeoutMs;
        const deadline = this.#healthy ? this.#deadline() : Promise.resolve('timeout');
        try {
            await Promise.race([this.#running ?? Promise.resolve(), deadline]);
        }
        finally {
            this.#draining = false;
            clearTimeout(this.#drainTimer);
            this.#abort.abort(new Error('bridge disposed'));
            // Cancellation is cooperative. A non-cooperative transport cannot keep
            // disposal suspended; its eventual completion is gated above and makes
            // no cursor, queue, health or diagnostic changes.
            void this.#running?.then(() => undefined);
        }
        return this.cursor;
    }
}
export const BRIDGE_CONTRACT = Object.freeze({ protocol: DOMAIN_PROTOCOL, projectionKey: PROJECTION_KEY, stateVersion: PROJECTION_VERSION });
export { domainEnvelopeWithVersionSchema };
//# sourceMappingURL=bridge.js.map