import { describe, expect, it } from 'vitest'
import { empaquetarTokenMp, mpPublicKey } from './mercadopago'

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
