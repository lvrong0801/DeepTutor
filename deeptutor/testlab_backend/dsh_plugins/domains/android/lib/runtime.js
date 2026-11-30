import { spawn } from 'node:child_process';
import { constants } from 'node:fs';
import { access, mkdir, stat, writeFile } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import { createHash } from 'node:crypto';
import { AndroidDomainError, PROJECTION_KEY, catalogMetadataSchema, } from "./contracts.js";
function digest(value) {
    return createHash('sha256').update(JSON.stringify(value) ?? 'undefined').digest('hex');
}
function parseCatalog(stdout, binding, requested) {
    if (!requested && binding.deviceIds.length === 0)
        return [];
    const allowed = new Set(binding.deviceIds);
    const devices = stdout.split(/\r?\n/).flatMap(line => {
        if (!line.trim() || line.startsWith('List of devices attached') || line.startsWith('*'))
            return [];
        const parts = line.trim().split(/\s+/);
        if (parts.length < 2)
            throw new AndroidDomainError('unavailable', 'invalid adb device row');
        const model = parts.find(part => part.startsWith('model:'))?.slice(6);
        return [{ id: parts[0], state: parts[1], model: model ? model.slice(0, 512) : null }];
    });
    const unknown = devices.find(device => !allowed.has(device.id));
    if (unknown)
        throw new AndroidDomainError('permission_denied', 'adb returned a device outside the binding');
    if (requested && !allowed.has(requested) || requested && !devices.some(device => device.id === requested)) {
        throw new AndroidDomainError('permission_denied', 'device is not an authorized attached device');
    }
    return requested ? devices.filter(device => device.id === requested) : devices;
}
export class AndroidExecutionRuntime {
    binding;
    #controllers = new Set();
    #writes = new Map();
    #records = new Map();
    #closed = false;
    constructor(binding) {
        this.binding = structuredClone(binding);
    }
    projection = (state, event) => {
        const previous = state ?? { catalogs: 0, lastCatalog: undefined };
        if (event.type !== 'tool/result' || event.data.message.isError || event.data.error !== undefined)
            return previous;
        const meta = event.data.meta;
        if (typeof meta !== 'object' || meta === null || !('domain' in meta) || meta.domain !== 'android')
            return previous;
        const result = catalogMetadataSchema.parse(meta);
        if (result.runId !== this.binding.runId || result.projectId !== this.binding.projectId
            || result.userId !== this.binding.userId || result.toolCallId !== event.data.message.toolCallId) {
            throw new AndroidDomainError('permission_denied', 'projection does not belong to this Android run');
        }
        return { catalogs: previous.catalogs + 1, lastCatalog: { devices: result.devices, count: result.devices.length } };
    };
    async execute(binding, raw, exec) {
        if (this.#closed)
            throw new AndroidDomainError('cancelled', 'Android runtime is closed');
        if (binding !== this.binding)
            throw new AndroidDomainError('permission_denied', 'device binding changed');
        if (exec.agent === undefined || exec.agent.session.id !== binding.sessionId) {
            throw new AndroidDomainError('permission_denied', 'Agent Session does not match the Android binding');
        }
        if (!exec.callId || !exec.rootCallId)
            throw new AndroidDomainError('permission_denied', 'native call attribution is required');
        if (!raw || typeof raw !== 'object' || Array.isArray(raw) || Object.keys(raw).some(key => key !== 'device_id')) {
            throw new AndroidDomainError('invalid_input', 'only device_id is accepted');
        }
        const deviceId = raw.device_id;
        if (deviceId !== undefined && (typeof deviceId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(deviceId.trim()))) {
            throw new AndroidDomainError('invalid_input', 'device_id must be a simple identifier');
        }
        const requested = typeof deviceId === 'string' ? deviceId.trim() || undefined : undefined;
        if (requested && !binding.deviceIds.includes(requested)) {
            throw new AndroidDomainError('permission_denied', 'requested device is not authorized');
        }
        if (binding.deviceIds.length === 0)
            return this.#commit(exec, []);
        if (this.#controllers.size >= binding.maxConcurrent)
            throw new AndroidDomainError('unavailable', 'another device lookup is in flight');
        const key = digest(exec.callId);
        const prior = this.#records.get(key);
        if (prior)
            return prior;
        if (this.#writes.has(key))
            return this.#writes.get(key).then(() => this.#records.get(key));
        const controller = new AbortController();
        const promise = this.#perform(binding, requested, exec, controller);
        this.#controllers.add(controller);
        this.#writes.set(key, promise.then(() => undefined));
        try {
            return await promise;
        }
        finally {
            this.#controllers.delete(controller);
            this.#writes.delete(key);
        }
    }
    async #validateBinary(path) {
        if (!/^adb(?:\.exe)?$/i.test(basename(path))) {
            throw new AndroidDomainError('permission_denied', 'only an authorized adb executable is permitted; .cmd is not accepted');
        }
        await access(path, constants.F_OK);
        const descriptor = await stat(path);
        if (!descriptor.isFile())
            throw new AndroidDomainError('invalid_input', 'adb path must be a file');
    }
    async #perform(binding, requested, exec, controller) {
        await this.#validateBinary(binding.executable);
        const abort = () => controller.abort(exec.signal.reason);
        exec.signal.addEventListener('abort', abort, { once: true });
        if (exec.signal.aborted)
            abort();
        const chunks = [];
        const errors = [];
        let length = 0;
        const child = spawn(binding.executable, ['devices', '-l'], {
            cwd: dirname(binding.executable), env: { PATH: dirname(binding.executable) },
            windowsHide: true, signal: controller.signal, shell: false,
        });
        let timer;
        try {
            const completed = new Promise((resolve, reject) => {
                child.stdout.on('data', (chunk) => {
                    length += chunk.length;
                    if (length > binding.outputMaxBytes) {
                        controller.abort();
                        reject(new AndroidDomainError('unavailable', 'adb output exceeds its byte limit'));
                        return;
                    }
                    chunks.push(chunk);
                });
                child.stderr.on('data', (chunk) => errors.push(chunk));
                child.once('error', () => reject(new AndroidDomainError('unavailable', 'adb could not be started')));
                child.once('close', code => {
                    const detail = Buffer.concat(errors).toString('utf8').trim().slice(-512);
                    const message = detail ? `adb device lookup failed: ${detail}` : 'adb device lookup failed';
                    return code === 0 ? resolve() : reject(new AndroidDomainError('unavailable', message));
                });
            });
            timer = setTimeout(() => controller.abort(), binding.timeoutMs);
            await completed;
            return this.#commit(exec, parseCatalog(Buffer.concat(chunks).toString('utf8'), binding, requested));
        }
        catch (error) {
            if (error instanceof AndroidDomainError)
                throw error;
            if (this.#closed || exec.signal.aborted)
                throw new AndroidDomainError('cancelled', 'device lookup was cancelled');
            throw new AndroidDomainError('unavailable', 'device lookup failed');
        }
        finally {
            if (timer)
                clearTimeout(timer);
            exec.signal.removeEventListener('abort', abort);
            this.#controllers.delete(controller);
        }
    }
    async #commit(exec, devices) {
        const result = catalogMetadataSchema.parse({
            protocol: 'testlab.domain.v1', domain: 'android', plugin: 'testlab-domain-android',
            schema: 'android/device-catalog.v1', runId: this.binding.runId,
            projectId: this.binding.projectId, userId: this.binding.userId,
            toolCallId: exec.callId, rootCallId: exec.rootCallId,
            outcome: 'device_catalog', recordedAt: new Date().toISOString(), devices,
            view: { kind: 'android-device-catalog', count: devices.length, sourceOfTruth: 'adb', command: 'devices -l' },
        });
        this.#records.set(digest(exec.callId), result);
        const path = join(dirname(this.binding.auditFile), `${digest(exec.callId)}.jsonl`);
        await mkdir(dirname(path), { recursive: true });
        await writeFile(path, JSON.stringify(result) + '\n', { flag: 'wx' });
        return result;
    }
    get state() {
        const results = [...this.#records.values()];
        const latest = results.at(-1);
        return { catalogs: results.length, lastCatalog: latest ? { devices: latest.devices, count: latest.devices.length } : undefined };
    }
    async close() {
        if (this.#closed)
            return;
        this.#closed = true;
        for (const controller of this.#controllers)
            controller.abort();
        await Promise.allSettled([...this.#writes.values()]);
    }
}
export async function registerAndroidProjection(ctx, runtime) {
    const registry = ctx.get('sessionProjections', false);
    if (registry === undefined)
        throw new Error('Android projection registry is unavailable');
    const handle = await registry.register({
        key: PROJECTION_KEY, stateVersion: 1, init: () => ({ catalogs: 0, lastCatalog: undefined }),
        apply: runtime.projection,
        wire: { viewSchema: { type: 'object' }, view: (state) => state },
    });
    return handle.dispose;
}
//# sourceMappingURL=runtime.js.map