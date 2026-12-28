import { type SubmitEvent, useCallback, useEffect, useRef, useState } from 'react'

import { ApiError, type Contact, LOST, type Order, type Payment, type Quote } from '../api'
import { go } from '../router'
import { explain, useMoney, useShop } from '../shop'
import { buzz, guardClosing } from '../telegram'
import { Empty, Link, Receipt, Title } from '../ui'

// The same rule as on the server.
export const PHONE = String.raw`\+?[0-9][0-9 \(\)\-]{7,18}[0-9]`

export function Checkout() {
  const { api, t, cart, readCart, put, say, session } = useShop()
  const [contact, setContact] = useState<Contact>({
    first_name: session.buyer.first_name.slice(0, 60),
    last_name: '',
    phone: '',
    city: '',
    address: '',
    note: '',
  })
  const [quote, setQuote] = useState<Quote | null>(null)
  const [payment, setPayment] = useState<Payment | null>(session.shop.payments[0] ?? null)
  const [busy, setBusy] = useState<'counting' | 'ordering' | null>(null)
  const [problem, setProblem] = useState('')
  const [lost, setLost] = useState(false)
  const [rate, setRate] = useState<string | null>(null)
  const asked = useRef(0)

  useEffect(() => {
    void readCart()
  }, [readCart])

  useEffect(() => {
    if (busy !== 'ordering' && !lost) return
    guardClosing(true)
    return () => {
      guardClosing(false)
    }
  }, [busy, lost])

  const ask = useCallback(
    async (shipping: string | null, why = ''): Promise<void> => {
      const mine = ++asked.current
      setBusy('counting')
      setProblem(why)
      setLost(false)
      setRate(shipping)
      try {
        const found = await api.call<Quote>('POST', '/quote', { contact, shipping_id: shipping })
        // The buyer may have chosen another delivery while this one was counted.
        if (mine === asked.current) setQuote(found)
      } catch (error) {
        if (mine !== asked.current) return
        setProblem(explain(t, error))
        if (error instanceof ApiError && error.code === 'invalid') setQuote(null)
      } finally {
        if (mine === asked.current) {
          setBusy(null)
          setRate(null)
        }
      }
    },
    [api, contact, t],
  )

  if (cart?.length === 0 && busy === null && !lost) {
    return (
      <Empty title={t.cart_empty_title} text={t.cart_empty_text}>
        <Link to={{ screen: 'catalog' }} className="button">
          {t.to_shelves}
        </Link>
      </Empty>
    )
  }

  if (!quote) {
    return (
      <ContactForm
        contact={contact}
        busy={busy !== null}
        problem={problem}
        onChange={setContact}
        onReady={() => void ask(null)}
      />
    )
  }

  /** Safe to repeat: the server turns one quote into one order, however many times we ask. */
  const order = async (): Promise<void> => {
    if (quote.id === null || payment === null || busy) return
    setBusy('ordering')
    setProblem('')
    try {
      const body = { quote_id: quote.id, payment }
      const made = await api.call<Order>('POST', '/orders', body)
      buzz(made.stage === 'rejected' ? 'error' : 'success')
      go({ screen: 'order', id: made.id }, { replace: true })
    } catch (error) {
      setBusy(null)
      if (!(error instanceof ApiError)) throw error
      buzz('error')
      setLost(error.code === LOST)
      if (error.code === LOST) return
      if (error.code === 'quote_outdated' || error.code === 'no_quote') {
        await ask(quote.shipping_id, t.errors.quote_outdated)
      } else if (error.code === 'still_placing') {
        say(explain(t, error))
        go({ screen: 'order', id: String(error.details.order_id) }, { replace: true })
      } else {
        setProblem(explain(t, error))
      }
    }
  }

  const takeRest = async (): Promise<void> => {
    try {
      for (const change of quote.changes) {
        if (change.kind !== 'price') await put(change.offer_id, () => change.available ?? 0)
      }
      await ask(quote.shipping_id)
    } catch (error) {
      say(explain(t, error))
    }
  }

  return (
    <Review
      quote={quote}
      rate={rate ?? quote.shipping_id}
      payment={payment}
      busy={busy}
      problem={problem}
      lost={lost}
      onEdit={() => {
        setQuote(null)
        setProblem('')
      }}
      onShipping={(id) => void ask(id)}
      onPayment={setPayment}
      onTakeRest={() => void takeRest()}
      onOrder={() => void order()}
    />
  )
}

function ContactForm({
  contact,
  busy,
  problem,
  onChange,
  onReady,
}: {
  contact: Contact
  busy: boolean
  problem: string
  onChange: (contact: Contact) => void
  onReady: () => void
}) {
  const { t } = useShop()
  const [wrong, setWrong] = useState<Partial<Record<keyof Contact, string>>>({})
  const form = useRef<HTMLFormElement>(null)

  const check = (input: HTMLInputElement | HTMLTextAreaElement): string =>
    input.validity.valueMissing || !input.value.trim()
      ? input.required
        ? t.required
        : ''
      : input.validity.patternMismatch
        ? t.bad_phone
        : ''

  const submit = (event: SubmitEvent): void => {
    event.preventDefault()
    if (busy || !form.current) return
    const fields = [...form.current.querySelectorAll<HTMLInputElement>('input, textarea')]
    const found = fields.map((input) => [input.name, check(input)] as const)
    setWrong(Object.fromEntries(found))
    const first = fields.find((_, index) => found[index]?.[1])
    if (first) {
      first.focus()
      buzz('warning')
    } else {
      onReady()
    }
  }

  const field = (
    name: keyof Contact,
    label: string,
    options: { autoComplete: string; max: number; tel?: boolean; hint?: string; long?: boolean },
  ) => {
    const problemId = `${name}-problem`
    const hintId = `${name}-hint`
    const described = [options.hint && hintId, wrong[name] && problemId].filter(Boolean).join(' ')
    const common = {
      id: name,
      name,
      value: contact[name],
      maxLength: options.max,
      autoComplete: options.autoComplete,
      required: !options.long,
      'aria-invalid': Boolean(wrong[name]),
      'aria-describedby': described || undefined,
      onChange: (event: { target: HTMLInputElement | HTMLTextAreaElement }) => {
        onChange({ ...contact, [name]: event.target.value })
        if (wrong[name]) setWrong({ ...wrong, [name]: check(event.target) })
      },
      onBlur: (event: { target: HTMLInputElement | HTMLTextAreaElement }) => {
        // An empty field is not a mistake until the buyer tries to go on.
        if (event.target.value) setWrong({ ...wrong, [name]: check(event.target) })
      },
    }
    return (
      <div className="field">
        <label htmlFor={name}>{label}</label>
        {options.long ? (
          <textarea rows={2} {...common} />
        ) : (
          <input
            type={options.tel ? 'tel' : 'text'}
            {...(options.tel ? { pattern: PHONE } : {})}
            enterKeyHint="next"
            {...common}
          />
        )}
        {options.hint && (
          <span id={hintId} className="field__hint">
            {options.hint}
          </span>
        )}
        <span id={problemId} className="field__problem">
          {wrong[name]}
        </span>
      </div>
    )
  }

  return (
    <>
      <p className="step">{t.step(1)}</p>
      <Title>{t.who}</Title>
      <form ref={form} className="paper form" noValidate onSubmit={submit}>
        <div className="form__pair">
          {field('first_name', t.first_name, { autoComplete: 'given-name', max: 60 })}
          {field('last_name', t.last_name, { autoComplete: 'family-name', max: 60 })}
        </div>
        {field('phone', t.phone, { autoComplete: 'tel', max: 20, tel: true, hint: t.phone_hint })}
        {field('city', t.city, { autoComplete: 'address-level2', max: 80 })}
        {field('address', t.address, { autoComplete: 'street-address', max: 160 })}
        {field('note', t.note, { autoComplete: 'off', max: 400, long: true })}
        <div role="alert">{problem && <p className="problem">{problem}</p>}</div>
        <div className="action">
          <button type="submit" className="button" aria-disabled={busy}>
            {busy ? t.counting : t.count}
          </button>
        </div>
      </form>
    </>
  )
}

function Review({
  quote,
  rate: wanted,
  payment,
  busy,
  problem,
  lost,
  onEdit,
  onShipping,
  onPayment,
  onTakeRest,
  onOrder,
}: {
  quote: Quote
  /** The delivery the buyer has chosen. It may be ahead of the quote while that is counted. */
  rate: string | null
  payment: Payment | null
  busy: 'counting' | 'ordering' | null
  problem: string
  lost: boolean
  onEdit: () => void
  onShipping: (id: string) => void
  onPayment: (payment: Payment) => void
  onTakeRest: () => void
  onOrder: () => void
}) {
  const { t, session } = useShop()
  const price = useMoney()
  const missing = quote.changes.some((change) => change.kind !== 'price')
  const chosen = quote.shipping.find((rate) => rate.id === quote.shipping_id) ?? null
  // Not `disabled`: that would throw the keyboard out of the field it is in.
  const frozen = busy === 'ordering' || lost

  return (
    <>
      <p className="step">{t.step(2)}</p>
      <Title>{t.review}</Title>
      <div role="alert">
        {quote.changes.length > 0 && (
          <div className="changes">
            <h2>{t.changed_title}</h2>
            <ul>
              {quote.changes.map((change) => (
                <li key={change.offer_id}>
                  {change.kind === 'price'
                    ? t.price_changed(
                        change.name,
                        price(change.was, quote.currency),
                        price(change.now, quote.currency),
                      )
                    : change.kind === 'less_stock'
                      ? t.less_stock(change.name, change.available ?? 0)
                      : t.out_of_stock(change.name)}
                </li>
              ))}
            </ul>
            {missing && (
              <button type="button" className="button button--quiet" onClick={onTakeRest}>
                {t.take_rest}
              </button>
            )}
          </div>
        )}
      </div>

      {quote.shipping.length > 0 ? (
        <fieldset className="paper choices" aria-disabled={frozen}>
          <legend>{t.delivery}</legend>
          {quote.shipping.map((rate) => (
            <div key={rate.id}>
              <input
                type="radio"
                id={rate.id}
                name="shipping"
                checked={rate.id === wanted}
                aria-disabled={frozen}
                onChange={() => {
                  if (!frozen) onShipping(rate.id)
                }}
              />
              <label htmlFor={rate.id}>
                <span>{rate.label}</span>
                <b>{price(rate.total_minor, quote.currency)}</b>
              </label>
            </div>
          ))}
        </fieldset>
      ) : (
        !missing && (
          <p className="problem" role="alert">
            {t.no_delivery}
          </p>
        )
      )}

      <fieldset className="paper choices" aria-disabled={frozen}>
        <legend>{t.payment}</legend>
        {session.shop.payments.map((kind) => (
          <div key={kind}>
            <input
              type="radio"
              id={kind}
              name="payment"
              checked={payment === kind}
              aria-disabled={frozen}
              aria-describedby={`${kind}-hint`}
              onChange={() => {
                if (!frozen) onPayment(kind)
              }}
            />
            <label htmlFor={kind}>
              <span>
                {t[kind]}
                <small id={`${kind}-hint`}>{t[`${kind}_hint`]}</small>
              </span>
            </label>
          </div>
        ))}
      </fieldset>

      <section aria-live="polite" aria-busy={busy === 'counting'}>
        <Receipt
          lines={quote.lines}
          shipping={chosen}
          total={quote.total_minor}
          currency={quote.currency}
        />
      </section>

      <div role="alert">
        {lost && <p className="problem">{t.lost}</p>}
        {problem && <p className="problem">{problem}</p>}
      </div>
      <div className="action">
        {!lost && (
          <button
            type="button"
            className="button button--quiet"
            aria-disabled={busy !== null}
            onClick={() => {
              if (!busy) onEdit()
            }}
          >
            {t.edit}
          </button>
        )}
        <button
          type="button"
          className="button"
          aria-disabled={busy !== null || quote.id === null || payment === null}
          onClick={onOrder}
        >
          {busy === 'ordering'
            ? t.ordering
            : busy === 'counting'
              ? t.counting
              : payment === 'card'
                ? t.order_and_pay
                : t.order}
        </button>
      </div>
    </>
  )
}
