import { createContext, useContext } from 'react'

import { type Api, ApiError, type CartItem, type Language, type Session } from './api'
import type { Texts } from './i18n'
import { money } from './money'

/** Everything the screens share. */
export interface Shop {
  api: Api
  session: Session
  language: Language
  t: Texts
  cart: CartItem[] | null
  /** The cart could not be read, which is not the same as an empty cart. */
  cartLost: boolean
  /** Ask the server what is in the cart. */
  readCart: () => Promise<void>
  /**
   * Change a quantity. Calls run one after another, and each starts from what the server said last.
   * False if there was nothing to change.
   */
  put: (offerId: number, next: (now: number) => number) => Promise<boolean>
  setBuyer: (change: Partial<Session['buyer']>) => void
  /** Say something short on the screen and to a screen reader. */
  say: (text: string) => void
}

export const ShopContext = createContext<Shop | null>(null)

export function useShop(): Shop {
  const shop = useContext(ShopContext)
  if (!shop) throw new Error('useShop outside of the app')
  return shop
}

export function useMoney(): (minor: number, currency?: string) => string {
  const { session, language } = useShop()
  return (minor, currency) => money(minor, currency ?? session.shop.currency, language)
}

export function explain(t: Texts, error: unknown): string {
  const code = error instanceof ApiError ? error.code : 'other'
  if (code === 'not_for_sale') return t.not_for_sale
  if (code === 'cart_full') return t.cart_full
  return t.errors[code] ?? t.errors.other ?? ''
}

/** The most that can be put in the cart. */
export function limit(item: { in_stock: boolean | null; stock_left: number | null }): number {
  if (!item.in_stock) return 0
  return Math.min(item.stock_left ?? 99, 99)
}

export function count(cart: CartItem[] | null): number {
  return (cart ?? []).reduce((sum, item) => sum + item.quantity, 0)
}
