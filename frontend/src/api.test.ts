import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, createIdempotentAttempt, estimateFare, getPaymentMethods, getPayments } from './api'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('API request handling', () => {
  it('uses the local IPv4 API address by default', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      regla_id: 'rule-1',
      moneda: 'ARS',
      desglose: {
        tarifa_base: 500,
        cargo_distancia: 300,
        cargo_tiempo: 100,
        multiplicador_demanda: 1,
        total: 900,
      },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    await estimateFare({ tipo_vehiculo: 'auto', distancia_km: 3, duracion_estimada_min: 5 })

    expect(fetchMock).toHaveBeenCalledWith(
      'http://127.0.0.1:8000/api/v1/tarifas/estimaciones',
      expect.objectContaining({ method: 'POST' }),
    )
  })

  it('reuses the same Idempotency-Key when a failed safe request is retried', async () => {
    const keys: string[] = []
    let requestCount = 0

    vi.stubGlobal('fetch', vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      keys.push(new Headers(init?.headers).get('Idempotency-Key') ?? '')
      requestCount += 1
      if (requestCount === 1) throw new TypeError('network unavailable')
      return new Response(JSON.stringify({
        regla_id: 'rule-1',
        moneda: 'ARS',
        desglose: {
          tarifa_base: 500,
          cargo_distancia: 300,
          cargo_tiempo: 100,
          multiplicador_demanda: 1,
          total: 900,
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }))

    const attempt = createIdempotentAttempt((key) =>
      estimateFare({ tipo_vehiculo: 'auto', distancia_km: 3, duracion_estimada_min: 5 }, undefined, key),
    )

    await expect(attempt.execute()).rejects.toBeInstanceOf(ApiError)
    await expect(attempt.execute()).resolves.toMatchObject({ desglose: { total: 900 } })

    expect(keys).toEqual([attempt.idempotencyKey, attempt.idempotencyKey])
  })

  it('sends the same UUID in X-Request-Id and X-Correlation-ID', async () => {
    let sent: Headers | undefined
    vi.stubGlobal('fetch', vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      sent = new Headers(init?.headers)
      return new Response(JSON.stringify({ page: 0, size: 100, total_elementos: 0, total_paginas: 0, items: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }))

    await getPayments('11111111-1111-4111-8111-111111111111')

    const requestId = sent?.get('X-Request-Id')
    expect(requestId).toMatch(/^[0-9a-f-]{36}$/)
    expect(sent?.get('X-Correlation-ID')).toBe(requestId)
  })

  it('prefers X-Request-Id over X-Correlation-ID in error responses', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      type: 'about:blank',
      title: 'No encontrado',
      status: 404,
    }), {
      status: 404,
      headers: {
        'Content-Type': 'application/problem+json',
        'X-Request-Id': 'req-prueba-1',
        'X-Correlation-ID': 'corr-prueba-otro',
      },
    })))

    const error = await getPayments('11111111-1111-4111-8111-111111111111').catch((value: unknown) => value)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 404, correlationId: 'req-prueba-1' })
  })

  it('requests up to 100 items per page (contract maximum)', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ page: 0, size: 100, total_elementos: 0, total_paginas: 0, items: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)

    await getPaymentMethods('11111111-1111-4111-8111-111111111111')

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('size=100'),
      expect.anything(),
    )
  })

  it('falls back to X-Correlation-ID: surfaces RFC 9457 title, detail, and the ID', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      type: 'about:blank',
      title: 'Solicitud inválida',
      status: 422,
      detail: 'La distancia debe ser mayor que cero.',
    }), {
      status: 422,
      headers: {
        'Content-Type': 'application/problem+json',
        'X-Correlation-ID': 'corr-prueba-1',
      },
    })))

    const error = await estimateFare({
      tipo_vehiculo: 'auto',
      distancia_km: 0,
      duracion_estimada_min: 5,
    }).catch((value: unknown) => value)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      title: 'Solicitud inválida',
      detail: 'La distancia debe ser mayor que cero.',
      correlationId: 'corr-prueba-1',
    })
  })
})
