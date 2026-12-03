import { useEffect, useId, useRef, useState } from 'react'
import { cargarSdkMercadoPago, empaquetarTokenMp, type MpBrickController, type MpCardFormData } from '../mercadopago'

const MONTO_REFERENCIA = 1000

export interface TarjetaTokenizada {
  token_pasarela: string
  payment_method_id: string
  ultimos_4?: string
}

interface Props {
  publicKey: string
  /** Se llama con el token ya empaquetado; el padre ejecuta POST /api/v1/medios-pago. */
  onToken: (tarjeta: TarjetaTokenizada) => void
  disabled?: boolean
  /** Email del comprador de prueba: si viene, el Brick no muestra el campo de email. */
  payerEmail?: string
  /** Texto del botón del Brick (por defecto "Pagar", que confunde: acá solo se guarda la tarjeta). */
  submitText?: string
}

/**
 * Card Payment Brick de Mercado Pago (Sandbox). Monta el formulario seguro de Mercado Pago
 * y desmonta el controlador al salir (seguro bajo React StrictMode).
 */
export default function MercadoPagoCardBrick({ publicKey, onToken, disabled, payerEmail = '', submitText = 'Guardar tarjeta' }: Props) {
  const containerId = `mp-card-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`
  const onTokenRef = useRef(onToken)
  const [estado, setEstado] = useState<'cargando' | 'listo' | 'error'>('cargando')

  useEffect(() => {
    onTokenRef.current = onToken
  }, [onToken])

  useEffect(() => {
    let cancelado = false
    let controller: MpBrickController | null = null
    // Con una public key inválida el SDK no avisa: si no está listo a tiempo, se muestra el error.
    const limite = window.setTimeout(() => {
      if (!cancelado) setEstado((e) => (e === 'cargando' ? 'error' : e))
    }, 15000)

    cargarSdkMercadoPago()
      .then(async () => {
        if (cancelado || !window.MercadoPago) return
        const mp = new window.MercadoPago(publicKey, { locale: 'es-AR' })
        const creado = await mp.bricks().create('cardPayment', containerId, {
          // Monto de referencia para validar la tarjeta (no se cobra). Con montos muy bajos el Brick
          // descarta medios con mínimo (débito, Naranja, Maestro…) y puede fallar al identificar la tarjeta.
          initialization: { amount: MONTO_REFERENCIA, ...(payerEmail ? { payer: { email: payerEmail } } : {}) },
          customization: {
            visual: {
              hidePaymentButton: false,
              hideFormTitle: true,
              texts: { formSubmit: submitText },
              style: { theme: 'default' },
            },
            paymentMethods: { maxInstallments: 1 },
          },
          callbacks: {
            onReady: () => { if (!cancelado) setEstado('listo') },
            // Los errores `non_critical` (validaciones, tarjeta no reconocida) los muestra el propio Brick.
            onError: (error?: { type?: string }) => {
              if (!cancelado && error?.type !== 'non_critical') setEstado('error')
            },
            onSubmit: (datos: MpCardFormData, extra?: { lastFourDigits?: string }) => {
              const ultimos = extra?.lastFourDigits
              onTokenRef.current({
                token_pasarela: empaquetarTokenMp(datos.token, datos.payment_method_id, datos.issuer_id),
                payment_method_id: datos.payment_method_id,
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
  }, [publicKey, containerId, payerEmail, submitText])

  return (
    <div className={`mp-brick-box ${estado}`} aria-busy={estado === 'cargando'} style={{ pointerEvents: disabled ? 'none' : undefined, opacity: disabled ? 0.6 : undefined }}>
      {/* Mientras carga, un esqueleto con la forma del formulario reserva su alto: el modal no salta. */}
      {estado !== 'error' && (
        <div className="mp-skel" aria-hidden="true">
          <i className="l" /><i className="f" />
          <span><i className="l" /><i className="l" /></span>
          <span><i className="f" /><i className="f" /></span>
          <i className="l" /><i className="f" />
          <i className="l" /><i className="f" />
          <i className="b" />
        </div>
      )}
      {estado === 'cargando' && <p className="sr-only">Cargando el formulario seguro de Mercado Pago…</p>}
      {estado === 'error' && <p className="hint">No se pudo cargar Mercado Pago. Cerrá y volvé a intentarlo en unos segundos.</p>}
      <div id={containerId} className="mp-brick-form" style={{ maxWidth: '100%', overflowX: 'hidden' }} />
    </div>
  )
}
