import { useEffect, useState } from 'react'

import type { CartItem } from '../api'
import { explain, limit, useMoney, useShop } from '../shop'
import { Empty, Link, Photo, Stepper, Title } from '../ui'

export function Cart() {
  const { t, cart, cartLost, readCart, put, say } = useShop()
  const price = useMoney()
  const [wanted, setWanted] = useState<Record<number, number>>({})

  useEffect(() => {
    void readCart()
  }, [readCart])

  if (cart === null && cartLost) {
    return (
      <Empty title={t.offline_title} text={t.offline_text}>
        <button type="button" className="button" onClick={() => void readCart()}>
          {t.retry}
        </button>
      </Empty>
    )
  }
  if (cart === null) {
    return (
      <p className="empty" role="status">
        {t.loading}
      </p>
    )
  }
  if (cart.length === 0) {
    return (
      <Empty title={t.cart_empty_title} text={t.cart_empty_text}>
        <Link to={{ screen: 'catalog' }} className="button">
          {t.to_shelves}
        </Link>
      </Empty>
    )
  }

  const change = async (item: CartItem, quantity: number): Promise<void> => {
    setWanted((old) => ({ ...old, [item.offer_id]: quantity }))
    if (quantity === 0) {
      // The button that had the focus is about to disappear.
      document.getElementById('content')?.focus({ preventScroll: true })
      say(t.removed(item.name))
    }
    try {
      await put(item.offer_id, () => quantity)
    } catch (error) {
      say(explain(t, error))
    } finally {
      setWanted((old) =>
        old[item.offer_id] === quantity
          ? Object.fromEntries(Object.entries(old).filter(([id]) => Number(id) !== item.offer_id))
          : old,
      )
    }
  }

  const rows = cart.map((item) => ({ ...item, quantity: wanted[item.offer_id] ?? item.quantity }))
  const sum = rows.reduce((all, item) => all + (item.price_minor ?? 0) * item.quantity, 0)
  const wrong = rows.some((item) => item.quantity > limit(item))

  return (
    <>
      <Title>{t.cart}</Title>
      <div className="receipt receipt--cart">
        <ul role="list">
          {rows
            .filter((item) => item.quantity > 0)
            .map((item) => {
              const most = limit(item)
              return (
                <li key={item.offer_id} className="line">
                  <Photo src={item.image} size={64} />
                  <div className="line__text">
                    {item.product_id === null ? (
                      <span className="line__name">{item.name}</span>
                    ) : (
                      <Link to={{ screen: 'product', id: item.product_id }} className="line__name">
                        {item.name}
                      </Link>
                    )}
                    {most === 0 ? (
                      <span className="left left--none">{t.unavailable}</span>
                    ) : item.quantity > most ? (
                      <span className="left left--none">{t.only(most)}</span>
                    ) : (
                      <span className="line__unit">{price(item.price_minor ?? 0)}</span>
                    )}
                  </div>
                  <Stepper
                    name={item.name}
                    quantity={item.quantity}
                    most={most}
                    onChange={(quantity) => void change(item, quantity)}
                  />
                  <span className="line__total">
                    {price((item.price_minor ?? 0) * item.quantity)}
                  </span>
                </li>
              )
            })}
        </ul>
        <p className="receipt__row receipt__row--total">
          <span>{t.goods}</span>
          <span>{price(sum)}</span>
        </p>
        <p className="receipt__small">{t.estimate}</p>
      </div>
      <div className="action">
        <Link to={{ screen: 'checkout' }} className={wrong ? 'button button--careful' : 'button'}>
          {t.checkout}
        </Link>
      </div>
    </>
  )
}
