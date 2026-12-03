import { describe, expect, it } from 'vitest'
import { aliasTarjetaMp, empaquetarTokenMp, mpPayerEmail, mpPublicKey } from './mercadopago'

describe('aliasTarjetaMp', () => {
  it('arma un nombre legible con la marca y los últimos 4', () => {
    expect(aliasTarjetaMp('visa', '3704')).toBe('Visa 3704')
    expect(aliasTarjetaMp('debmaster', '0604')).toBe('Mastercard Débito 0604')
    expect(aliasTarjetaMp('naranja')).toBe('Naranja')
    expect(aliasTarjetaMp('otra_marca', '12')).toBe('Otra_marca')
    expect(aliasTarjetaMp('', '1234')).toBe('Tarjeta 1234')
  })
})

describe('mpPayerEmail', () => {
  it('usa un email de prueba por defecto y recorta el configurado', () => {
    expect(mpPayerEmail({})).toBe('comprador.prueba@testuser.com')
    expect(mpPayerEmail({ VITE_MP_PAYER_EMAIL: '  ' })).toBe('comprador.prueba@testuser.com')
    expect(mpPayerEmail({ VITE_MP_PAYER_EMAIL: ' comprador@testuser.com ' })).toBe('comprador@testuser.com')
  })
})

describe('empaquetarTokenMp', () => {
  it('arma mp|token|medio y agrega el emisor si viene', () => {
    expect(empaquetarTokenMp('card_tok_1', 'visa')).toBe('mp|card_tok_1|visa')
    expect(empaquetarTokenMp(' card_tok_2 ', 'master', 310)).toBe('mp|card_tok_2|master|310')
    expect(empaquetarTokenMp('card_tok_3', 'amex', null)).toBe('mp|card_tok_3|amex')
  })

  it('rechaza datos vacíos, separadores o tokens de más de 255', () => {
    expect(() => empaquetarTokenMp('', 'visa')).toThrow()
    expect(() => empaquetarTokenMp('a|b', 'visa')).toThrow()
    expect(() => empaquetarTokenMp('tok', '')).toThrow()
    expect(() => empaquetarTokenMp('x'.repeat(260), 'visa')).toThrow()
  })
})

describe('mpPublicKey', () => {
  it('devuelve vacío cuando no hay public key (modo manual sin scripts externos)', () => {
    expect(mpPublicKey({})).toBe('')
    expect(mpPublicKey({ VITE_MP_PUBLIC_KEY: '  ' })).toBe('')
    expect(mpPublicKey({ VITE_MP_PUBLIC_KEY: 'TEST-abc' })).toBe('TEST-abc')
  })
})
