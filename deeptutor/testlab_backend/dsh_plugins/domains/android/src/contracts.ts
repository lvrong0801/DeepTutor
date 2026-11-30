import { z } from 'zod'

export const DOMAIN_ID = 'android'
export const PLUGIN_ID = 'testlab-domain-android'
export const DOMAIN_PROTOCOL = 'testlab.domain.v1'
export const RUNTIME_PROTOCOL = 'testlab.android.runtime.v1'
export const CATALOG_SCHEMA = 'android/device-catalog.v1'
export const PROJECTION_KEY = 'android-devices'

const identifier = z.string().trim().min(1).max(128)
export const runtimeBindingSchema = z.strictObject({
  protocol: z.literal(RUNTIME_PROTOCOL), runId: identifier,
  projectId: identifier, userId: identifier, sessionId: identifier,
  executable: z.string().trim().min(1).max(2048),
  auditFile: z.string().trim().min(1).max(2048),
  deviceIds: z.array(identifier).max(32).default([]),
  scriptWorkspace: z.string().trim().min(1).max(2048).optional(),
  scenarioIds: z.array(z.uuid()).max(32).default([]),
  scriptTimeoutSeconds: z.number().int().min(1).max(3600).default(300),
  timeoutMs: z.number().int().min(100).max(30_000).default(5_000),
  outputMaxBytes: z.number().int().min(1024).max(1_048_576).default(65_536),
  maxConcurrent: z.number().int().min(1).max(2).default(1),
})
export type AndroidBinding = z.infer<typeof runtimeBindingSchema>
export interface AndroidDevice { id: string; state: string; model: string | null }

export const catalogMetadataSchema = z.strictObject({
  protocol: z.literal(DOMAIN_PROTOCOL), domain: z.literal(DOMAIN_ID), plugin: z.literal(PLUGIN_ID),
  schema: z.literal(CATALOG_SCHEMA), runId: identifier, projectId: identifier, userId: identifier,
  toolCallId: identifier, rootCallId: identifier,
  outcome: z.literal('device_catalog'), recordedAt: z.iso.datetime(),
  devices: z.array(z.strictObject({
    id: identifier, state: identifier, model: z.string().max(512).nullable(),
  })),
  view: z.strictObject({
    kind: z.literal('android-device-catalog'), count: z.number().int().min(0),
    sourceOfTruth: z.literal('adb'), command: z.literal('devices -l'),
  }),
})
export type AndroidCatalogMetadata = z.infer<typeof catalogMetadataSchema>
export type AndroidProjectionState = {
  catalogs: number
  lastCatalog: { devices: readonly AndroidDevice[]; count: number } | undefined
}

export class AndroidDomainError extends Error {
  readonly code: 'invalid_input' | 'permission_denied' | 'unavailable' | 'timeout' | 'cancelled'
  constructor(code: AndroidDomainError['code'], message: string) {
    super(`[${code}] ${message}`)
    this.name = 'AndroidDomainError'
    this.code = code
  }
}

export function parseAndroidBinding(value: unknown): Readonly<AndroidBinding> {
  return Object.freeze(runtimeBindingSchema.parse(value))
}
