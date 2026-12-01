import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, createIdempotentAttempt, estimateFare } from './api'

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

  it('surfaces RFC 9457 title, detail, and X-Correlation-ID', async () => {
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
