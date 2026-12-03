const API_BASE_URL = (import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '')
const KEYCLOAK_URL = (import.meta.env.VITE_KEYCLOAK_URL || 'http://localhost:8080').replace(/\/+$/, '')
const KEYCLOAK_REALM = (import.meta.env.VITE_KEYCLOAK_REALM || 'ds-2026-realm').trim()

export type AuthSession = 'none' | 'cliente' | 'conductor' | 'operador'
type ActiveAccount = Exclude<AuthSession, 'none'>

const DEMO_ACCOUNTS: Record<ActiveAccount, { clientId: string; username: string; secretKey: string }> = {
  cliente: { clientId: 'm7-pruebas-cliente', username: 'cliente-e2e', secretKey: 'e2e-pass-123' },
  conductor: { clientId: 'm7-pruebas-conductor', username: 'conductor-e2e', secretKey: 'e2e-pass-123' },
  operador: { clientId: 'm7-pruebas', username: 'operador-e2e', secretKey: 'e2e-pass-123' },
}

let activeSession: AuthSession = 'none'
const tokenCache = new Map<ActiveAccount, { token: string; expiresAt: number }>()
const inflightTokens = new Map<ActiveAccount, Promise<string | null>>()

export function setAuthSession(session: AuthSession) {
  activeSession = session
}

export function getAuthSession(): AuthSession {
  return activeSession
}

export function clearAuthTokenCache() {
  tokenCache.clear()
  inflightTokens.clear()
}

async function resolveAccessToken(): Promise<string | null> {
  const session = activeSession
  if (session === 'none') return null

  const cached = tokenCache.get(session)
  if (cached && Date.now() < cached.expiresAt) return cached.token

  const pending = inflightTokens.get(session)
  if (pending) return pending

  const account = DEMO_ACCOUNTS[session]
  const url = `${KEYCLOAK_URL}/realms/${encodeURIComponent(KEYCLOAK_REALM)}/protocol/openid-connect/token`
  const form = new URLSearchParams({
    grant_type: 'password',
    client_id: account.clientId,
    username: account.username,
    password: account.secretKey,
  })

  const promise = (async (): Promise<string | null> => {
    try {
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: form.toString(),
      })
      if (!resp.ok) return null
      const payload = (await resp.json()) as { access_token?: unknown; expires_in?: unknown }
      if (typeof payload.access_token !== 'string' || !payload.access_token) return null
      const ttlSeconds = typeof payload.expires_in === 'number' ? payload.expires_in : 60
      tokenCache.set(session, {
        token: payload.access_token,
        expiresAt: Date.now() + Math.max(10, ttlSeconds - 15) * 1000,
      })
      return payload.access_token
    } catch {
      // Si Keycloak no está levantado (modo desarrollo con AUTH_DISABLED=true), degrada sin romper la UI.
      return null
    } finally {
      inflightTokens.delete(session)
    }
  })()

  inflightTokens.set(session, promise)
  return promise
}

export type FareEstimateRequest = {
  tipo_vehiculo: 'auto' | 'moto'
  distancia_km: number
  duracion_estimada_min: number
}

export type FareEstimate = {
  regla_id: string
  moneda: 'ARS'
  desglose: {
    tarifa_base: number
    cargo_distancia: number
    cargo_tiempo: number
    multiplicador_demanda: number
    total: number
  }
}

export type PaymentMethodType = 'tarjeta' | 'billetera_virtual' | 'efectivo'

export type PaymentMethod = {
  id: string
  cliente_id: string
  tipo: PaymentMethodType
  ultimos_4?: string | null
  alias?: string | null
  predeterminado: boolean
  creado_en: string
}

export type PaymentMethodRequest = {
  cliente_id: string
  tipo: PaymentMethodType
  token_pasarela?: string
  ultimos_4?: string
  alias?: string
  predeterminado: boolean
}

export type PaymentMethodUpdate = {
  predeterminado?: true
  alias?: string
}

export type Payment = {
  id: string
  concepto: 'viaje' | 'cargo_cancelacion'
  viaje_id?: string | null
  reserva_id?: string | null
  cliente_id: string
  beneficiario_id?: string | null
  monto: number
  monto_reembolsado: number
  moneda: 'ARS'
  metodo?: PaymentMethodType | null
  estado: 'pendiente' | 'aprobado' | 'rechazado' | 'reembolsado' | 'reembolsado_parcial'
  referencia_externa?: string | null
  creado_en: string
  actualizado_en: string
}

export type Settlement = {
  id: string
  beneficiario_id: string
  periodo_desde: string
  periodo_hasta: string
  pago_ids: string[]
  monto_bruto: number
  comision_plataforma: number
  cobrado_en_efectivo: number
  monto_neto: number
  moneda: 'ARS'
  estado: 'pendiente' | 'transferida' | 'anulada'
  referencia_transferencia?: string | null
  creada_en: string
  actualizada_en: string
}

export type Balance = {
  beneficiario_id: string
  saldo_pendiente_liquidar: number
  liquidado_pendiente_transferir: number
  total_transferido: number
  moneda: 'ARS'
}

type Page<T> = {
  page: number
  size: number
  total_elementos: number
  total_paginas: number
  items: T[]
}

type ProblemDetails = {
  title?: unknown
  detail?: unknown
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly title: string,
    readonly detail: string,
    readonly correlationId?: string,
  ) {
    super(title)
    this.name = 'ApiError'
  }
}

export function createIdempotentAttempt<T>(execute: (key: string) => Promise<T>) {
  const idempotencyKey = crypto.randomUUID()
  return {
    idempotencyKey,
    execute: () => execute(idempotencyKey),
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function formatDetail(value: unknown): string {
  if (typeof value === 'string') return value
  if (Array.isArray(value)) {
    return value
      .map((item) => {
        if (isRecord(item) && typeof item.msg === 'string') return item.msg
        if (isRecord(item) && typeof item.message === 'string') return item.message
        return ''
      })
      .filter(Boolean)
      .join(' · ')
  }
  if (isRecord(value)) {
    return Object.entries(value)
      .map(([key, detail]) => `${key}: ${formatDetail(detail)}`)
      .filter((entry) => !entry.endsWith(': '))
      .join(' · ')
  }
  return ''
}

function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === 'AbortError'
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {},
  signal?: AbortSignal,
  idempotencyKey?: string,
): Promise<T> {
  // Contrato oficial: X-Request-Id. RNF-14: X-Correlation-ID. Se envía el mismo UUID en ambos.
  const requestId = crypto.randomUUID()
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json, application/problem+json')
  headers.set('X-Request-Id', requestId)
  headers.set('X-Correlation-ID', requestId)
  if (init.body) headers.set('Content-Type', 'application/json')
  if (idempotencyKey) headers.set('Idempotency-Key', idempotencyKey)

  if (!headers.has('Authorization')) {
    const token = await resolveAccessToken()
    if (token) headers.set('Authorization', `Bearer ${token}`)
  }

  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers,
      signal,
    })
  } catch (error) {
    if (isAbortError(error)) throw error
    throw new ApiError(
      0,
      'No se pudo conectar con M7',
      'Comprobá que la API esté activa y que VITE_API_URL apunte a su dirección.',
      requestId,
    )
  }

  if (response.status === 401 && activeSession !== 'none') {
    tokenCache.delete(activeSession)
  }

  const responseRequestId =
    response.headers.get('X-Request-Id') ??
    response.headers.get('X-Correlation-ID') ??
    requestId
  if (response.status === 204) return undefined as T

  const responseText = await response.text()
  let data: unknown
  if (responseText) {
    try {
      data = JSON.parse(responseText)
    } catch {
      data = undefined
    }
  }

  if (!response.ok) {
    const problem = isRecord(data) ? (data as ProblemDetails) : undefined
    throw new ApiError(
      response.status,
      typeof problem?.title === 'string' ? problem.title : `Error HTTP ${response.status}`,
      problem ? formatDetail(problem.detail) || 'La solicitud fue rechazada por la API.' : 'La API devolvió un error sin detalles.',
      responseRequestId,
    )
  }
  if (data === undefined) {
    throw new ApiError(502, 'Respuesta inválida', 'La API devolvió una respuesta vacía o JSON inválido.', responseRequestId)
  }
  return data as T
}

export function estimateFare(
  body: FareEstimateRequest,
  signal?: AbortSignal,
  idempotencyKey?: string,
) {
  return requestJson<FareEstimate>(
    '/api/v1/tarifas/estimaciones',
    { method: 'POST', body: JSON.stringify(body) },
    signal,
    idempotencyKey,
  )
}

export async function getPaymentMethods(clientId: string, signal?: AbortSignal, idempotencyKey?: string) {
  const query = new URLSearchParams({ cliente_id: clientId, size: '100' })
  const page = await requestJson<Page<PaymentMethod>>(
    `/api/v1/medios-pago?${query}`,
    {},
    signal,
    idempotencyKey,
  )
  return page.items
}

export function registerPaymentMethod(body: PaymentMethodRequest, idempotencyKey?: string) {
  return requestJson<PaymentMethod>(
    '/api/v1/medios-pago',
    { method: 'POST', body: JSON.stringify(body) },
    undefined,
    idempotencyKey,
  )
}

export function updatePaymentMethod(id: string, body: PaymentMethodUpdate, idempotencyKey?: string) {
  return requestJson<PaymentMethod>(
    `/api/v1/medios-pago/${encodeURIComponent(id)}`,
    { method: 'PATCH', body: JSON.stringify(body) },
    undefined,
    idempotencyKey,
  )
}

export function removePaymentMethod(id: string, idempotencyKey?: string) {
  return requestJson<void>(
    `/api/v1/medios-pago/${encodeURIComponent(id)}`,
    { method: 'DELETE' },
    undefined,
    idempotencyKey,
  )
}

export async function getPayments(clientId: string, signal?: AbortSignal, idempotencyKey?: string) {
  const query = new URLSearchParams({ cliente_id: clientId, size: '100' })
  const page = await requestJson<Page<Payment>>(
    `/api/v1/pagos?${query}`,
    {},
    signal,
    idempotencyKey,
  )
  return page.items
}

export function getBalance(driverId: string, signal?: AbortSignal, idempotencyKey?: string) {
  return requestJson<Balance>(
    `/api/v1/liquidaciones/saldos/${encodeURIComponent(driverId)}`,
    {},
    signal,
    idempotencyKey,
  )
}

export type FareRule = {
  id: string
  tipo_vehiculo: 'auto' | 'moto'
  tarifa_base: number
  precio_por_km: number
  precio_por_minuto: number
  tarifa_minima: number
  cargo_cancelacion: number
  activa: boolean
}

export async function getActiveRules(signal?: AbortSignal) {
  const query = new URLSearchParams({ solo_activas: 'true', size: '100' })
  const page = await requestJson<Page<FareRule>>(`/api/v1/tarifas/reglas?${query}`, {}, signal)
  return page.items
}

export function createSettlement(
  body: { beneficiario_id: string; periodo_desde: string; periodo_hasta: string },
  idempotencyKey?: string,
) {
  return requestJson<Settlement>(
    '/api/v1/liquidaciones',
    { method: 'POST', body: JSON.stringify(body) },
    undefined,
    idempotencyKey,
  )
}

export function confirmTransfer(id: string, reference: string, idempotencyKey?: string) {
  return requestJson<Settlement>(
    `/api/v1/liquidaciones/${encodeURIComponent(id)}/transferencia`,
    { method: 'POST', body: JSON.stringify({ referencia_transferencia: reference }) },
    undefined,
    idempotencyKey,
  )
}

export function voidSettlement(id: string, idempotencyKey?: string) {
  return requestJson<Settlement>(
    `/api/v1/liquidaciones/${encodeURIComponent(id)}/anulacion`,
    { method: 'POST' },
    undefined,
    idempotencyKey,
  )
}

export async function getSettlements(driverId: string, signal?: AbortSignal, idempotencyKey?: string) {
  const query = new URLSearchParams({ beneficiario_id: driverId, size: '100' })
  const page = await requestJson<Page<Settlement>>(
    `/api/v1/liquidaciones?${query}`,
    {},
    signal,
    idempotencyKey,
  )
  return page.items
}
