import { useEffect, useState } from 'react'

import type { Order } from '../api'
import { explain, useMoney, useShop } from '../shop'
import { Empty, Link, Title } from '../ui'
import { mood } from './OrderScreen'

export function Orders() {
  const { api, t, language } = useShop()
  const price = useMoney()
  const [orders, setOrders] = useState<Order[] | null>(null)
  const [problem, setProblem] = useState('')

  useEffect(() => {
    let here = true
    api.get<{ items: Order[] }>('/orders').then(
      (found) => {
        if (here) setOrders(found.items)
      },
      (error: unknown) => {
        if (here) setProblem(explain(t, error))
      },
    )
    return () => {
      here = false
    }
  }, [api, t])

  if (problem) return <Empty title={t.offline_title} text={problem} />
  if (!orders) {
    return (
      <p className="empty" role="status">
        {t.loading}
      </p>
    )
  }
  if (orders.length === 0) {
    return (
      <Empty title={t.orders_empty_title} text={t.orders_empty_text}>
        <Link to={{ screen: 'catalog' }} className="button">
          {t.to_shelves}
        </Link>
      </Empty>
    )
  }
  const day = new Intl.DateTimeFormat(language, { day: 'numeric', month: 'long' })
  return (
    <>
      <Title>{t.orders}</Title>
      <ul className="slips" role="list">
        {orders.map((order) => (
          <li key={order.id}>
            <Link to={{ screen: 'order', id: order.id }} className="slip">
              <span className="slip__top">
                <b>{order.number ? `№ ${order.number}` : t.placing_title}</b>
                <span>{day.format(new Date(order.created_at))}</span>
              </span>
              <span className="slip__what">{order.lines.map((line) => line.name).join(', ')}</span>
              <span className="slip__top">
                <span className={`mark mark--${mood(order.stage)}`}>
                  {(t.stages[order.stage] ?? t.stages.other)?.[0]}
                </span>
                <b>{price(order.total_minor, order.currency)}</b>
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </>
  )
}
