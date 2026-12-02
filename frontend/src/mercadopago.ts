/**
 * Integración opcional con Mercado Pago Checkout Bricks.
 * Solo se activa si VITE_MP_PUBLIC_KEY está definida; si no, no se carga ningún script externo.
 * La tarjeta se tokeniza en el navegador (iframe de Mercado Pago): M7 nunca ve el número ni el CVV.
 */

export const MP_SDK_URL = 'https://sdk.mercadopago.com/js/v2'

export function mpPublicKey(env: { VITE_MP_PUBLIC_KEY?: string } = import.meta.env): string {
  return (env.VITE_MP_PUBLIC_KEY ?? '').trim()
}

/** Email genérico de Sandbox (dominio de usuarios de prueba de Mercado Pago). */
export const MP_PAYER_EMAIL_PRUEBA = 'comprador.prueba@testuser.com'

/**
 * Email que se le pasa al Brick para que no muestre ese campo. Al guardar la tarjeta no se usa:
 * al cobrar, el backend manda su propio `MP_DEFAULT_PAYER_EMAIL` y M7 no guarda emails (RNF-19).
 * `VITE_MP_PAYER_EMAIL` permite usar el email del comprador de prueba.
 */
export function mpPayerEmail(env: { VITE_MP_PAYER_EMAIL?: string } = import.meta.env): string {
  return (env.VITE_MP_PAYER_EMAIL ?? '').trim() || MP_PAYER_EMAIL_PRUEBA
}

const NOMBRES_MEDIO_MP: Record<string, string> = {
  visa: 'Visa',
  debvisa: 'Visa Débito',
  master: 'Mastercard',
  debmaster: 'Mastercard Débito',
  amex: 'American Express',
  maestro: 'Maestro',
  naranja: 'Naranja',
  cabal: 'Cabal',
  debcabal: 'Cabal Débito',
}

/** Nombre por defecto de una tarjeta cargada con el Brick: "Visa 3704", "Mastercard Débito", … */
export function aliasTarjetaMp(paymentMethodId: string, ultimos4?: string): string {
  const id = paymentMethodId.trim().toLowerCase()
  const base = NOMBRES_MEDIO_MP[id] ?? (id ? id.charAt(0).toUpperCase() + id.slice(1) : 'Tarjeta')
  return ultimos4 && /^\d{4}$/.test(ultimos4) ? `${base} ${ultimos4}` : base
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
