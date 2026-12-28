import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { Api, ApiError, type CartItem, type Language, type Session } from './api'
import { TEXTS } from './i18n'
import { back, useRoute } from './router'
import { Cart } from './screens/Cart'
import { Catalog } from './screens/Catalog'
import { Checkout } from './screens/Checkout'
import { OrderScreen } from './screens/OrderScreen'
import { Orders } from './screens/Orders'
import { ProductScreen } from './screens/ProductScreen'
import { Settings } from './screens/Settings'
import { type Shop, ShopContext, count } from './shop'
import { hasBack, initData, onBack, showBack } from './telegram'
import { Icon, Link } from './ui'

type Entry =
  | { state: 'loading' }
  | { state: 'closed' | 'offline'; language?: Language }
  | { state: 'open'; session: Session }

const api = new Api(initData)
const guess: Language = /^(uk|ru|be)\b/.test(navigator.language) ? 'uk' : 'en'

export function App() {
  const [entry, setEntry] = useState<Entry>({ state: 'loading' })

  const enter = useCallback(() => {
    api.enter().then(
      (session) => {
        setEntry({ state: 'open', session })
      },
      (error: unknown) => {
        const refused = error instanceof ApiError && error.code === 'not_allowed'
        setEntry({ state: refused ? 'closed' : 'offline' })
      },
    )
  }, [])
  useEffect(() => {
    api.onClosed = () => {
      // The buyer may have chosen another language than the phone has.
      setEntry({ state: 'closed', language: document.documentElement.lang as Language })
    }
    enter()
  }, [enter])

  if (entry.state === 'open') return <OpenShop first={entry.session} />

  const language = (entry.state !== 'loading' && entry.language) || guess
  const t = TEXTS[language]
  return (
    <main className="empty" lang={language}>
      {entry.state === 'loading' ? (
        <p role="status">{t.loading}</p>
      ) : (
        <div role="alert">
          <h1>{entry.state === 'closed' ? t.closed_title : t.offline_title}</h1>
          <p>{entry.state === 'closed' ? t.closed_text : t.offline_text}</p>
          {entry.state === 'offline' && (
            <button type="button" className="button" onClick={enter}>
              {t.retry}
            </button>
          )}
        </div>
      )}
    </main>
  )
}

function OpenShop({ first }: { first: Session }) {
  const [session, setSession] = useState(first)
  const [cart, setCart] = useState<CartItem[] | null>(null)
  const [cartLost, setCartLost] = useState(false)
  const known = useRef<CartItem[] | null>(null)
  const [message, setMessage] = useState('')
  const route = useRoute()
  const queue = useRef<Promise<unknown>>(Promise.resolve())
  const language = session.buyer.language
  const t = TEXTS[language]

  useEffect(() => {
    document.documentElement.lang = language
  }, [language])

  useEffect(() => {
    onBack(back)
  }, [])
  const top = route.screen === 'catalog' || route.screen === 'cart' || route.screen === 'orders'
  useEffect(() => {
    showBack(!top)
  }, [top])

  // Words about one screen are out of place on the next. `say` speaks a moment later, so it can be
  // called right before going there.
  const place = `${route.screen}/${'id' in route ? route.id : ''}`
  useEffect(
    () => () => {
      setMessage('')
    },
    [place],
  )

  const say = useCallback((text: string) => {
    // The same text twice is not announced unless it disappears in between.
    setMessage('')
    window.setTimeout(() => {
      setMessage(text)
    }, 50)
  }, [])
  useEffect(() => {
    if (!message) return
    const timer = window.setTimeout(() => {
      setMessage('')
    }, 5000)
    return () => {
      window.clearTimeout(timer)
    }
  }, [message])

  const inTurn = useCallback(<T,>(work: () => Promise<T>): Promise<T> => {
    const mine = queue.current.then(work)
    queue.current = mine.catch(() => undefined)
    return mine
  }, [])
  const ask = useCallback(async (quantity?: { of: number; is: number }): Promise<CartItem[]> => {
    const { items } = await (quantity
      ? api.call<{ items: CartItem[] }>('PUT', `/cart/${quantity.of}`, { quantity: quantity.is })
      : api.get<{ items: CartItem[] }>('/cart'))
    known.current = items
    setCart(items)
    setCartLost(false)
    return items
  }, [])
  const readCart = useCallback(
    () =>
      inTurn(() => ask()).then(
        () => undefined,
        () => {
          setCartLost(true)
        },
      ),
    [inTurn, ask],
  )
  const put = useCallback(
    (offerId: number, next: (now: number) => number): Promise<boolean> =>
      inTurn(async () => {
        const items = known.current ?? (await ask())
        const now = items.find((item) => item.offer_id === offerId)?.quantity ?? 0
        const is = next(now)
        if (is !== now) await ask({ of: offerId, is })
        return is !== now
      }),
    [inTurn, ask],
  )
  useEffect(() => {
    void readCart()
  }, [readCart])

  const shop: Shop = useMemo(
    () => ({
      api,
      session,
      language,
      t,
      cart,
      cartLost,
      readCart,
      put,
      say,
      setBuyer: (change) => {
        setSession((old) => ({ ...old, buyer: { ...old.buyer, ...change } }))
      },
    }),
    [session, language, t, cart, cartLost, readCart, put, say],
  )
  const inCart = count(cart)

  return (
    <ShopContext value={shop}>
      <a className="skip" href="#content">
        {t.skip}
      </a>
      <main>
        {!top && !hasBack && (
          <button type="button" className="back" onClick={back}>
            <Icon name="back" />
            {t.back}
          </button>
        )}
        {/* The shelves stay where they were when the buyer comes back. */}
        <Catalog shown={route.screen === 'catalog'} />
        {route.screen === 'product' && <ProductScreen key={route.id} id={route.id} />}
        {route.screen === 'cart' && <Cart />}
        {route.screen === 'checkout' && <Checkout />}
        {route.screen === 'orders' && <Orders />}
        {route.screen === 'order' && <OrderScreen key={route.id} id={route.id} />}
        {route.screen === 'settings' && <Settings />}
      </main>
      <div className="toast" role="status">
        {message && <span>{message}</span>}
      </div>
      {route.screen !== 'checkout' && (
        <nav className="tabs" aria-label={t.sections}>
          <Link to={{ screen: 'catalog' }} current={route.screen === 'catalog'}>
            <Icon name="shelves" />
            {t.catalog}
          </Link>
          <Link to={{ screen: 'cart' }} current={route.screen === 'cart'}>
            <span className="tabs__icon">
              <Icon name="cart" />
              {inCart > 0 && (
                <span className="tabs__count" key={inCart} aria-hidden="true">
                  {inCart}
                </span>
              )}
            </span>
            {t.cart}
            {inCart > 0 && <span className="visually-hidden">, {inCart}</span>}
          </Link>
          <Link to={{ screen: 'orders' }} current={route.screen === 'orders'}>
            <Icon name="orders" />
            {t.orders}
          </Link>
        </nav>
      )}
    </ShopContext>
  )
}
