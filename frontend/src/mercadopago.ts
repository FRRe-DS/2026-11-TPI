/**
 * Integración opcional con Mercado Pago Checkout Bricks.
 * Solo se activa si VITE_MP_PUBLIC_KEY está definida; si no, no se carga ningún script externo.
 * La tarjeta se tokeniza en el navegador (iframe de Mercado Pago): M7 nunca ve el número ni el CVV.
 */

export const MP_SDK_URL = 'https://sdk.mercadopago.com/js/v2'

export function mpPublicKey(env: { VITE_MP_PUBLIC_KEY?: string } = import.meta.env): string {
  return (env.VITE_MP_PUBLIC_KEY ?? '').trim()
}

/** Formato que entiende el backend: `mp|<card_token>|<payment_method_id>[|<issuer_id>]`. */
export function empaquetarTokenMp(token: string, paymentMethodId: string, issuerId?: string | number | null): string {
  const t = token.trim()
  const pm = paymentMethodId.trim()
  if (!t || !pm || t.includes('|') || pm.includes('|')) throw new Error('Token de Mercado Pago inválido')
  const issuer = issuerId === undefined || issuerId === null ? '' : String(issuerId).trim()
  const token_pasarela = issuer ? `mp|${t}|${pm}|${issuer}` : `mp|${t}|${pm}`
  if (token_pasarela.length > 255) throw new Error('Token de Mercado Pago demasiado largo')
  return token_pasarela
}

export interface MpCardFormData {
  token: string
  payment_method_id: string
  issuer_id?: string | number | null
}

export interface MpBrickController {
  unmount: () => void | Promise<void>
}

export interface MpBricksBuilder {
  create: (brick: 'cardPayment', containerId: string, settings: Record<string, unknown>) => Promise<MpBrickController>
}

export interface MpInstance {
  bricks: () => MpBricksBuilder
}

declare global {
  interface Window {
    MercadoPago?: new (publicKey: string, options?: { locale?: string }) => MpInstance
  }
}

let sdkPromise: Promise<void> | null = null

/** Carga el SDK v2 una sola vez (StrictMode monta dos veces los efectos). */
export function cargarSdkMercadoPago(): Promise<void> {
  if (window.MercadoPago) return Promise.resolve()
  if (sdkPromise) return sdkPromise
  sdkPromise = new Promise<void>((resolve, reject) => {
    const script = document.createElement('script')
    script.src = MP_SDK_URL
    script.async = true
    script.onload = () => resolve()
    script.onerror = () => {
      sdkPromise = null
      script.remove()
      reject(new Error('No se pudo cargar Mercado Pago'))
    }
    document.head.appendChild(script)
  })
  return sdkPromise
}
