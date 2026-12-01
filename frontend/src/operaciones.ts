import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from './api'

/*
 * Simulador de "Respuesta del servidor" (solo demostración).
 * - normal:  la solicitud va directo a la API M7.
 * - rechazo: el navegador responde un 4xx de regla de negocio sin llamar a la API.
 * - falla:   el primer intento con cada Idempotency-Key responde 503 sin llamar a la API;
 *            "Reintentar" reenvía la misma clave y llega a la API real.
 */
export type ServerMode = 'normal' | 'rechazo' | 'falla'
export type SimOp = 'estimar' | 'consulta' | 'medio' | 'baja' | 'liq' | 'transf'

let serverMode: ServerMode = 'normal'
export const setServerMode = (mode: ServerMode) => { serverMode = mode }

const PROB: Record<SimOp, { rej: [number, string, string]; dep: string }> = {
  estimar: { rej: [422, 'Datos fuera de rango', 'La distancia supera el máximo permitido para estimar un viaje urbano.'], dep: 'El servicio de rutas (M4) no respondió a tiempo.' },
  consulta: { rej: [403, 'Acceso denegado', 'Tu cuenta no tiene permiso para ver estos datos.'], dep: 'La base de datos de M7 tardó demasiado en responder.' },
  medio: { rej: [422, 'Medio de pago rechazado', 'La pasarela no aceptó esta tarjeta. Revisá los datos o probá con otro medio.'], dep: 'La pasarela de pagos no respondió a tiempo.' },
  baja: { rej: [409, 'No se puede dar de baja', 'Hay un pago pendiente asociado a este medio. Podrás darlo de baja cuando se resuelva.'], dep: 'La pasarela de pagos no respondió a tiempo.' },
  liq: { rej: [409, 'Período ya liquidado', 'Ya existe una liquidación para ese conductor en esas fechas.'], dep: 'La base de datos de M7 tardó demasiado en responder.' },
  transf: { rej: [409, 'La liquidación cambió de estado', 'Otra persona la modificó recién. Actualizá la lista y volvé a intentar.'], dep: 'El servicio de transferencias no respondió a tiempo.' },
}

const attempts = new Map<string, number>()

function simulated(op: SimOp, key: string, signal: AbortSignal): Promise<void> {
  const count = (attempts.get(key) ?? 0) + 1
  attempts.set(key, count)
  if (serverMode === 'normal') return Promise.resolve()
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      const corr = crypto.randomUUID()
      if (serverMode === 'rechazo') {
        const [status, title, detail] = PROB[op].rej
        reject(new ApiError(status, title, detail, corr))
      } else if (count === 1) {
        reject(new ApiError(503, 'Servicio no disponible', `${PROB[op].dep} No se aplicó ningún cambio.`, corr))
      } else {
        resolve()
      }
    }, 450 + Math.random() * 300)
    signal.addEventListener('abort', () => {
      clearTimeout(timer)
      reject(new DOMException('Cancelada', 'AbortError'))
    })
  })
}

export type OpSpec<T> = {
  op: SimOp
  method: string
  path: string
  wait: string
  /** Solo para lecturas o cálculos sin efecto: cancelar no deja cambios a medias. */
  cancellable?: boolean
  execute: (signal: AbortSignal, key: string) => Promise<T>
  onOk: (result: T) => void
}

export type OpState =
  | { phase: 'load'; spec: OpSpec<never>; key: string; retry: boolean }
  | { phase: 'cancel' }
  | { phase: 'rej' | 'err'; spec: OpSpec<never>; key: string; error: ApiError }

export function useOperaciones() {
  const [ops, setOps] = useState<Record<string, OpState | undefined>>({})
  const controllers = useRef<Record<string, AbortController>>({})

  useEffect(() => () => Object.values(controllers.current).forEach((c) => c.abort()), [])

  const run = useCallback(<T,>(id: string, spec: OpSpec<T>, key: string = crypto.randomUUID()) => {
    controllers.current[id]?.abort()
    const controller = new AbortController()
    controllers.current[id] = controller
    const anySpec = spec as unknown as OpSpec<never>
    setOps((s) => ({ ...s, [id]: { phase: 'load', spec: anySpec, key, retry: attempts.has(key) } }))

    simulated(spec.op, key, controller.signal)
      .then(() => spec.execute(controller.signal, key))
      .then((result) => {
        if (controller.signal.aborted) return
        setOps((s) => ({ ...s, [id]: undefined }))
        spec.onOk(result)
      })
      .catch((error: unknown) => {
        if (controllers.current[id] !== controller) return
        if (controller.signal.aborted || (error instanceof Error && error.name === 'AbortError')) {
          setOps((s) => ({ ...s, [id]: { phase: 'cancel' } }))
          return
        }
        const apiError = error instanceof ApiError
          ? error
          : new ApiError(0, 'Ocurrió un error inesperado', error instanceof Error ? error.message : 'La solicitud no pudo completarse.')
        const isErr = apiError.status === 0 || apiError.status >= 500
        setOps((s) => ({ ...s, [id]: { phase: isErr ? 'err' : 'rej', spec: anySpec, key, error: apiError } }))
      })
      .finally(() => {
        if (controllers.current[id] === controller) delete controllers.current[id]
      })
  }, [])

  const retry = useCallback((id: string) => {
    const state = ops[id]
    if (state && (state.phase === 'err' || state.phase === 'rej')) run(id, state.spec, state.key)
  }, [ops, run])

  const cancel = useCallback((id: string) => controllers.current[id]?.abort(), [])
  const close = useCallback((id: string) => setOps((s) => ({ ...s, [id]: undefined })), [])
  const busy = (id: string) => ops[id]?.phase === 'load'

  return { ops, run, retry, cancel, close, busy }
}

export type Operaciones = ReturnType<typeof useOperaciones>
