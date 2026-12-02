import { useEffect, useId, useRef, useState } from 'react'
import { cargarSdkMercadoPago, empaquetarTokenMp, type MpBrickController, type MpCardFormData } from '../mercadopago'

export interface TarjetaTokenizada {
  token_pasarela: string
  ultimos_4?: string
}

interface Props {
  publicKey: string
  /** Se llama con el token ya empaquetado; el padre ejecuta POST /api/v1/medios-pago. */
  onToken: (tarjeta: TarjetaTokenizada) => void
  disabled?: boolean
}

/**
 * Card Payment Brick de Mercado Pago (Sandbox). Monta el formulario seguro de Mercado Pago
 * y desmonta el controlador al salir (seguro bajo React StrictMode).
 */
export default function MercadoPagoCardBrick({ publicKey, onToken, disabled }: Props) {
  const containerId = `mp-card-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`
  const onTokenRef = useRef(onToken)
  const [estado, setEstado] = useState<'cargando' | 'listo' | 'error'>('cargando')

  useEffect(() => {
    onTokenRef.current = onToken
  }, [onToken])

  useEffect(() => {
    let cancelado = false
    let controller: MpBrickController | null = null
    // Con una public key inválida el SDK no avisa: si no está listo a tiempo, se ofrece el modo manual.
    const limite = window.setTimeout(() => {
      if (!cancelado) setEstado((e) => (e === 'cargando' ? 'error' : e))
    }, 15000)

    cargarSdkMercadoPago()
      .then(async () => {
        if (cancelado || !window.MercadoPago) return
        const mp = new window.MercadoPago(publicKey, { locale: 'es-AR' })
        const creado = await mp.bricks().create('cardPayment', containerId, {
          initialization: { amount: 1 },
          customization: {
            visual: { hidePaymentButton: false, style: { theme: 'default' } },
            paymentMethods: { maxInstallments: 1 },
          },
          callbacks: {
            onReady: () => { if (!cancelado) setEstado('listo') },
            onError: () => { if (!cancelado) setEstado('error') },
            onSubmit: (datos: MpCardFormData, extra?: { lastFourDigits?: string }) => {
              const ultimos = extra?.lastFourDigits
              onTokenRef.current({
                token_pasarela: empaquetarTokenMp(datos.token, datos.payment_method_id, datos.issuer_id),
                ...(ultimos && /^\d{4}$/.test(ultimos) ? { ultimos_4: ultimos } : {}),
              })
              return Promise.resolve()
            },
          },
        })
        if (cancelado) void creado.unmount()
        else controller = creado
      })
      .catch(() => { if (!cancelado) setEstado('error') })

    return () => {
      cancelado = true
      window.clearTimeout(limite)
      if (controller) void controller.unmount()
    }
  }, [publicKey, containerId])

  return (
    <div aria-busy={estado === 'cargando'} style={{ pointerEvents: disabled ? 'none' : undefined, opacity: disabled ? 0.6 : undefined }}>
      {estado === 'cargando' && <p className="note">Cargando el formulario seguro de Mercado Pago…</p>}
      {estado === 'error' && <p className="hint">No se pudo cargar Mercado Pago. Probá de nuevo o usá el modo manual.</p>}
      <div id={containerId} style={{ maxWidth: '100%', overflowX: 'hidden' }} />
    </div>
  )
}
