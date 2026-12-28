import { useCallback, useEffect, useRef, useState } from 'react'

import { ApiError, type Order } from '../api'
import { explain, useMoney, useShop } from '../shop'
import { type InvoiceStatus, buzz, openInvoice } from '../telegram'
import { Empty, Link, Receipt, Title } from '../ui'

export function mood(stage: string): 'wait' | 'good' | 'bad' {
  if (['processing', 'completed', 'paid'].includes(stage)) return 'good'
  if (['rejected', 'cancelled', 'failed', 'refunded'].includes(stage)) return 'bad'
  return 'wait'
}

/** How soon to look again. Null means that only a manager can change something, and the bot tells. */
function patience(order: Order, checking: boolean): number | null {
  if (checking || ['placing', 'cancelling', 'paid'].includes(order.stage)) return 2000
  if (order.stage === 'to_pay') return order.invoice_url ? 10_000 : 1500
  return null
}

export function OrderScreen({ id }: { id: string }) {
  const { api, t, say, readCart } = useShop()
  const price = useMoney()
  const [order, setOrder] = useState<Order | null>(null)
  const [problem, setProblem] = useState('')
  const [invoice, setInvoice] = useState<InvoiceStatus | 'unknown' | null>(null)
  const [busy, setBusy] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)

  const look = useCallback(async (): Promise<void> => {
    try {
      setOrder(await api.get<Order>(`/orders/${id}`))
      setProblem('')
    } catch (error) {
      setProblem(error instanceof ApiError ? error.code : 'other')
    }
  }, [api, id])

  useEffect(() => {
    // The first look, and one more every time the buyer returns to the window.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void look()
    const again = (): void => {
      if (document.visibilityState === 'visible') void look()
    }
    document.addEventListener('visibilitychange', again)
    return () => {
      document.removeEventListener('visibilitychange', again)
    }
  }, [look])

  // The goods leave the cart when the shop accepts the order, and stay there if it does not.
  const created = order !== null && order.stage !== 'placing'
  useEffect(() => {
    if (created) void readCart()
  }, [created, readCart])

  const checking = invoice === 'paid' || invoice === 'pending'
  const wait = order ? patience(order, checking && order.stage === 'to_pay') : problem ? 3000 : null
  useEffect(() => {
    if (wait === null) return
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void look()
    }, wait)
    return () => {
      window.clearInterval(timer)
    }
  }, [wait, look])

  if (!order) {
    if (problem === 'no_order') {
      return (
        <Empty title={t.orders_empty_title} text={t.errors.other ?? ''}>
          <Link to={{ screen: 'orders' }} className="button">
            {t.orders}
          </Link>
        </Empty>
      )
    }
    return (
      <p className="empty" role="status">
        {problem ? t.offline_title : t.loading}
      </p>
    )
  }

  const [name, more] = t.stages[order.stage] ?? t.stages.other ?? ['', '']
  const reason = order.rejection ? (t.errors[order.rejection.code] ?? '') : ''
  const time = order.pay_until
    ? new Intl.DateTimeFormat('uk', { hour: '2-digit', minute: '2-digit' }).format(
        new Date(order.pay_until),
      )
    : ''

  const pay = async (url: string): Promise<void> => {
    setInvoice(null)
    const status = await openInvoice(url)
    setInvoice(status)
    if (status === 'failed') buzz('error')
    await look()
  }

  const cancel = async (): Promise<void> => {
    dialog.current?.close()
    setBusy(true)
    try {
      setOrder(await api.call<Order>('POST', `/orders/${id}/cancel`))
    } catch (error) {
      buzz('error')
      say(explain(t, error))
      await look()
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Title>{order.number ? t.number(order.number) : t.placing_title}</Title>
      <Receipt
        lines={order.lines}
        shipping={order.shipping}
        total={order.total_minor}
        currency={order.currency}
      >
        <div className="stamp-place" role="status">
          <span key={order.stage} className={`stamp stamp--${mood(order.stage)}`}>
            {name}
          </span>
          {(reason || more) && <p>{[reason, more].filter(Boolean).join(' ')}</p>}
          {order.stage === 'to_pay' && time && <p>{t.pay_until(time)}</p>}
          {order.stage === 'to_pay' && checking && <p>{t.checking}</p>}
          {order.stage === 'to_pay' && invoice === 'cancelled' && <p>{t.pay_cancelled}</p>}
          {order.stage === 'to_pay' && invoice === 'failed' && (
            <p className="problem">{t.pay_failed}</p>
          )}
        </div>
      </Receipt>
      {order.number && order.stage !== 'cancelled' && <p className="aside">{t.ask}</p>}
      <div className="action">
        {order.stage === 'rejected' && (
          <Link to={{ screen: 'cart' }} className="button">
            {t.back_to_cart}
          </Link>
        )}
        {order.can_cancel && !checking && (
          <button
            type="button"
            className="button button--quiet button--careful"
            aria-disabled={busy}
            onClick={() => dialog.current?.showModal()}
          >
            {t.cancel}
          </button>
        )}
        {order.stage === 'to_pay' && !checking && (
          <button
            type="button"
            className="button"
            aria-disabled={!order.invoice_url}
            onClick={() => {
              if (order.invoice_url) void pay(order.invoice_url)
            }}
          >
            {order.invoice_url ? t.pay(price(order.total_minor, order.currency)) : t.pay_preparing}
          </button>
        )}
      </div>
      <dialog ref={dialog} aria-labelledby="cancel-title">
        <h2 id="cancel-title">{t.cancel_title}</h2>
        <p>{t.cancel_text}</p>
        <div className="dialog__buttons">
          <button type="button" className="button button--careful" onClick={() => void cancel()}>
            {t.cancel}
          </button>
          <button
            type="button"
            className="button button--quiet"
            onClick={() => dialog.current?.close()}
          >
            {t.keep}
          </button>
        </div>
      </dialog>
    </>
  )
}
