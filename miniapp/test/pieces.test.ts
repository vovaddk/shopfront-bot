import { afterEach, describe, expect, it } from 'vitest'

import type { Offer } from '../src/api'
import { TEXTS } from '../src/i18n'
import { money, tag } from '../src/money'
import { address, back, go, parse } from '../src/router'
import { PHONE } from '../src/screens/Checkout'
import { pick } from '../src/screens/ProductScreen'
import { limit } from '../src/shop'

const plain = (text: string): string => text.replace(/\s/g, ' ')

describe('money', () => {
  it('drops empty kopiykas and keeps the others', () => {
    expect(plain(money(124000, 'UAH', 'uk'))).toBe('1 240 ₴')
    expect(plain(money(124050, 'UAH', 'uk'))).toBe('1 240,50 ₴')
    expect(plain(money(124005, 'EUR', 'en'))).toBe('€1,240.05')
    expect(plain(money(500, 'JPY', 'en'))).toBe('¥500')
  })

  it('cuts an amount for a price tag', () => {
    const cut = tag(8905, 'UAH', 'uk')
    expect(cut).toEqual({ before: '', whole: '89', cents: '05', after: '₴' })
    expect(tag(8900, 'USD', 'en')).toEqual({ before: '$', whole: '89', cents: '', after: '' })
    expect(tag(500, 'JPY', 'en').whole).toBe('500')
  })
})

describe('router', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/')
  })

  it('reads the addresses the bot sends', () => {
    const id = '0f8fad5b-d9cb-469f-a165-70867728950e'
    expect(parse(`?screen=orders/${id}`)).toEqual({ screen: 'order', id })
    expect(parse('?screen=cart')).toEqual({ screen: 'cart' })
    expect(parse('?screen=product/12')).toEqual({ screen: 'product', id: 12 })
  })

  it.each(['', '?screen=', '?screen=product/x', '?screen=orders/../1', '?screen=nothing'])(
    'shows something sensible for %s',
    (search) => {
      expect(['catalog', 'orders']).toContain(parse(search).screen)
    },
  )

  it('writes addresses it can read', () => {
    for (const route of [
      { screen: 'product', id: 7 },
      { screen: 'settings' },
      { screen: 'order', id: '0f8fad5b-d9cb-469f-a165-70867728950e' },
    ] as const) {
      expect(parse(address(route))).toEqual(route)
    }
  })

  it('goes back to the shelves when there is no history', () => {
    window.history.replaceState(null, '', '/?screen=product/7')
    back()
    expect(window.location.search).toBe('?screen=catalog')
  })

  it('does not add the same screen to the history twice', () => {
    go({ screen: 'cart' })
    const { length } = window.history
    go({ screen: 'cart' })
    expect(window.history.length).toBe(length)
  })
})

describe('offers', () => {
  const offer = (id: number, size: string, colour: string, stock: number): Offer => ({
    id,
    options: { size, colour },
    label: '',
    price_minor: 1,
    regular_minor: 1,
    in_stock: stock > 0,
    stock_left: stock,
    image: null,
  })
  const offers = [offer(1, 'S', 'red', 1), offer(2, 'L', 'red', 0), offer(3, 'L', 'blue', 5)]

  it('keeps the other option when it can', () => {
    expect(pick(offers, { size: 'S', colour: 'red' }, 'size', 'L')?.id).toBe(2)
  })

  it('moves to an existing offer when it cannot', () => {
    expect(pick(offers, { size: 'S', colour: 'red' }, 'colour', 'blue')?.id).toBe(3)
    expect(pick(offers, {}, 'colour', 'green')).toBeUndefined()
  })

  it('knows how much can be bought', () => {
    expect(limit({ in_stock: true, stock_left: 3 })).toBe(3)
    expect(limit({ in_stock: true, stock_left: null })).toBe(99)
    expect(limit({ in_stock: false, stock_left: 3 })).toBe(0)
    expect(limit({ in_stock: null, stock_left: null })).toBe(0)
  })
})

describe('texts', () => {
  it('has the same words in both languages', () => {
    for (const part of ['stages', 'errors'] as const) {
      expect(Object.keys(TEXTS.en[part]).sort()).toEqual(Object.keys(TEXTS.uk[part]).sort())
    }
  })

  it.each([
    [1, '1 товар'],
    [3, '3 товари'],
    [5, '5 товарів'],
    [21, '21 товар'],
  ])('counts goods in Ukrainian: %i', (n, expected) => {
    expect(TEXTS.uk.found(n)).toBe(expected)
  })
})

it('accepts the same phones as the server', () => {
  const pattern = new RegExp(`^(?:${PHONE})$`, 'v')
  for (const phone of ['+380 50 123 45 67', '0501234567', '+38 (050) 123-45-67']) {
    expect(phone).toMatch(pattern)
  }
  for (const phone of ['12345', 'call me maybe', '+380501234567;']) {
    expect(phone).not.toMatch(pattern)
  }
})
