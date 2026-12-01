import { useEffect, useRef, useState } from 'react'
import { ApiError, createIdempotentAttempt } from './api'

export type FeedbackState =
  | 'loading'
  | 'confirmation'
  | 'rejection'
  | 'cancellation'
  | 'error'
  | 'recovery'

export type ActionFeedback = {
  state: FeedbackState
  title: string
  detail: string
  correlationId?: string
}

export type ActionSpec<T> = {
  title: string
  successDetail: string
  execute: (signal: AbortSignal | undefined, idempotencyKey: string) => Promise<T>
  onSuccess?: (result: T) => void
  cancellable?: boolean
  retryable?: boolean
}

export function useActionRunner() {
  const [feedback, setFeedback] = useState<ActionFeedback | null>(null)
  const [pending, setPending] = useState(false)
  const [retryAvailable, setRetryAvailable] = useState(false)
  const [canCancel, setCanCancel] = useState(false)
  const controllerRef = useRef<AbortController | null>(null)
  const retryRef = useRef<(() => Promise<void>) | null>(null)
  const pendingRef = useRef(false)

  useEffect(() => () => controllerRef.current?.abort(), [])

  function run<T>(spec: ActionSpec<T>) {
    if (pendingRef.current) return

    pendingRef.current = true
    setPending(true)
    setRetryAvailable(false)
    retryRef.current = null

    const controller = spec.cancellable ? new AbortController() : null
    controllerRef.current = controller
    setCanCancel(Boolean(controller))

    const attempt = createIdempotentAttempt((idempotencyKey) =>
      spec.execute(controller?.signal, idempotencyKey),
    )

    async function execute(isRetry: boolean): Promise<void> {
      controllerRef.current = controller
      setCanCancel(Boolean(controller))
      setFeedback({
        state: isRetry ? 'recovery' : 'loading',
        title: isRetry ? 'Reintentando solicitud' : spec.title,
        detail: isRetry
          ? 'Se conserva la misma Idempotency-Key para evitar duplicar la operación.'
          : 'La solicitud está en curso.',
      })

      try {
        const result = await attempt.execute()
        spec.onSuccess?.(result)
        retryRef.current = null
        setRetryAvailable(false)
        setFeedback({
          state: 'confirmation',
          title: 'Operación confirmada',
          detail: spec.successDetail,
        })
      } catch (error) {
        if (controller?.signal.aborted || (error instanceof Error && error.name === 'AbortError')) {
          retryRef.current = null
          setRetryAvailable(false)
          setFeedback({
            state: 'cancellation',
            title: 'Solicitud cancelada',
            detail: 'La consulta se detuvo. Podés volver a intentarlo cuando quieras.',
          })
          return
        }

        const apiError = error instanceof ApiError ? error : null
        const state = apiError && apiError.status >= 400 && apiError.status < 500
          ? 'rejection'
          : 'error'
        const canRetry = Boolean(
          spec.retryable &&
          (!apiError || apiError.status === 0 || apiError.status >= 500),
        )

        retryRef.current = canRetry ? () => execute(true) : null
        setRetryAvailable(canRetry)
        setFeedback({
          state,
          title: apiError?.title ?? 'Ocurrió un error inesperado',
          detail: apiError?.detail ?? (error instanceof Error ? error.message : 'La solicitud no pudo completarse.'),
          correlationId: apiError?.correlationId,
        })
      } finally {
        pendingRef.current = false
        setPending(false)
        setCanCancel(false)
        if (controllerRef.current === controller) controllerRef.current = null
      }
    }

    void execute(false)
  }

  function retry() {
    if (!pendingRef.current && retryRef.current) {
      pendingRef.current = true
      setPending(true)
      setRetryAvailable(false)
      setCanCancel(Boolean(controllerRef.current))
      void retryRef.current()
    }
  }

  function cancel() {
    controllerRef.current?.abort()
  }

  function clearFeedback() {
    setFeedback(null)
    setRetryAvailable(false)
    retryRef.current = null
  }

  return { feedback, pending, retryAvailable, canCancel, run, retry, cancel, clearFeedback }
}
