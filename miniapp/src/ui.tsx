import { type ReactNode, useEffect, useRef } from 'react'

import type { Line, Rate } from './api'
import { type Route, address, go } from './router'
import { tag } from './money'
import { useMoney, useShop } from './shop'

/** Moves focus to the heading of a new screen, so that a screen reader says where we are. */
export function Title({ children, quiet = false }: { children: ReactNode; quiet?: boolean }) {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    const element = heading.current
    if (!element) return
    document.title = element.textContent
    if (quiet) return
    window.scrollTo(0, 0)
    element.focus({ preventScroll: true })
  }, [quiet])
  return (
    <h1 id="content" ref={heading} tabIndex={-1}>
      {children}
    </h1>
  )
}

export function Link({
  to,
  children,
  className,
  current,
  onClick,
}: {
  to: Route
  children: ReactNode
  className?: string
  current?: boolean
  onClick?: () => void
}) {
  return (
    <a
      href={address(to)}
      className={className}
      aria-current={current ? 'page' : undefined}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey) return
        event.preventDefault()
        onClick?.()
        go(to)
      }}
    >
      {children}
    </a>
  )
}

/** The big price of a shelf label: hryvnias large, kopiykas small. */
export function Price({
  minor,
  regular,
  from = false,
}: {
  minor: number
  regular?: number | null
  from?: boolean
}) {
  const { session, language, t } = useShop()
  const say = useMoney()
  const cut = tag(minor, session.shop.currency, language)
  const sale = regular !== null && regular !== undefined && regular > minor
  return (
    <span className={sale ? 'price price--sale' : 'price'}>
      <span className="visually-hidden">
        {sale ? `${t.sale}. ` : ''}
        {from ? `${t.from} ` : ''}
        {say(minor)}
        {sale ? `, ${t.was} ${say(regular)}` : ''}
      </span>
      <span aria-hidden="true" className="price__figure">
        {from && <small>{t.from}</small>}
        {cut.before && <span className="price__sign">{cut.before}</span>}
        <span className="price__whole">{cut.whole}</span>
        <span className="price__side">
          {cut.cents && <span className="price__cents">{cut.cents}</span>}
          {cut.after && <span className="price__sign">{cut.after}</span>}
        </span>
      </span>
      {sale && (
        <s aria-hidden="true" className="price__was">
          {say(regular)}
        </s>
      )}
    </span>
  )
}

export function Photo({
  src,
  alt = '',
  size,
  eager = false,
}: {
  src: string | null
  alt?: string
  size: number
  eager?: boolean
}) {
  if (!src)
    return (
      <span
        className="photo photo--none"
        role={alt ? 'img' : undefined}
        aria-label={alt || undefined}
      />
    )
  return (
    <img
      className="photo"
      src={src}
      alt={alt}
      width={size}
      height={size}
      loading={eager ? 'eager' : 'lazy'}
      decoding="async"
    />
  )
}

export function Stepper({
  name,
  quantity,
  most,
  onChange,
}: {
  name: string
  quantity: number
  most: number
  onChange: (quantity: number) => void
}) {
  const { t } = useShop()
  // When the shop has less than this, one step down goes to what it has.
  const down = Math.min(quantity - 1, most)
  const last = down <= 0
  return (
    <div className="stepper" role="group" aria-label={`${t.quantity}: ${name}`}>
      <button
        type="button"
        aria-label={last ? t.remove(name) : t.less(name)}
        onClick={() => {
          onChange(Math.max(down, 0))
        }}
      >
        {last ? <Icon name="bin" /> : <Icon name="minus" />}
      </button>
      <span className="stepper__value" aria-live="polite">
        {quantity}
      </span>
      <button
        type="button"
        aria-label={t.more_of(name)}
        aria-disabled={quantity >= most}
        onClick={() => {
          if (quantity < most) onChange(quantity + 1)
        }}
      >
        <Icon name="plus" />
      </button>
    </div>
  )
}

/** Rows of a paper receipt with dotted leaders. */
export function Receipt({
  lines,
  shipping,
  total,
  currency,
  children,
}: {
  lines: Line[]
  shipping: Rate | null
  total: number
  currency: string
  children?: ReactNode
}) {
  const { t } = useShop()
  const say = useMoney()
  const goods = lines.reduce((sum, line) => sum + line.total_minor, 0)
  const rest = total - goods - (shipping?.total_minor ?? 0)
  return (
    <div className="receipt">
      {children}
      <dl>
        {lines.map((line) => (
          <div className="receipt__row" key={line.offer_id}>
            <dt>
              {line.name}
              {line.quantity > 1 && (
                <small>
                  {' '}
                  {line.quantity}&nbsp;×&nbsp;{say(line.unit_minor, currency)}
                </small>
              )}
            </dt>
            <dd>{say(line.total_minor, currency)}</dd>
          </div>
        ))}
        {shipping && (
          <div className="receipt__row">
            <dt>
              {t.delivery}: {shipping.label}
            </dt>
            <dd>{say(shipping.total_minor, currency)}</dd>
          </div>
        )}
        {rest !== 0 && (
          <div className="receipt__row">
            <dt>{t.fees}</dt>
            <dd>{say(rest, currency)}</dd>
          </div>
        )}
        <div className="receipt__row receipt__row--total">
          <dt>{t.total}</dt>
          <dd>{say(total, currency)}</dd>
        </div>
      </dl>
    </div>
  )
}

export function Empty({
  title,
  text,
  children,
}: {
  title: string
  text: string
  children?: ReactNode
}) {
  return (
    <div className="empty">
      <Title>{title}</Title>
      <p>{text}</p>
      {children}
    </div>
  )
}

const ICONS = {
  shelves: 'M4 3v18M20 3v18M4 9h16M4 17h16M8 9V5h4v4M13 17v-5h4v5',
  cart: 'M5 8h14l-1.5 12h-11zM9 8a3 3 0 0 1 6 0',
  orders: 'M6 3h12v18l-2-1.5L14 21l-2-1.5L10 21l-2-1.5L6 21zM9 8h6M9 12h6',
  settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  bin: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13',
  search: 'M11 4a7 7 0 1 1 0 14 7 7 0 0 1 0-14zM16 16l4 4',
  back: 'M14 6l-6 6 6 6',
}

export function Icon({ name }: { name: keyof typeof ICONS }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  )
}
