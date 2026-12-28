import { type CSSProperties, useCallback, useEffect, useRef, useState } from 'react'

import type { Category, ProductCard } from '../api'
import { explain, useShop } from '../shop'
import { Icon, Link, Photo, Price } from '../ui'

interface Shelf {
  items: ProductCard[]
  next: number | null
}

export function Catalog({ shown }: { shown: boolean }) {
  const { api, session, t, language } = useShop()
  const [categories, setCategories] = useState<Category[]>([])
  const [category, setCategory] = useState<number | null>(null)
  const [text, setText] = useState('')
  const [words, setWords] = useState('')
  const [shelf, setShelf] = useState<Shelf | null>(null)
  const [problem, setProblem] = useState('')
  const asked = useRef(0)
  const scroll = useRef(0)
  const heading = useRef<HTMLHeadingElement>(null)
  const opened = useRef(false)

  const load = useCallback(
    async (offset: number) => {
      const mine = ++asked.current
      const query = new URLSearchParams({ offset: String(offset) })
      if (category !== null) query.set('category', String(category))
      if (words) query.set('q', words)
      try {
        const path = `/products?${query.toString()}`
        const found = await api.get<{ items: ProductCard[]; next_offset: number | null }>(path)
        // A slow answer to an old question must not replace the answer to a new one.
        if (mine !== asked.current) return
        setProblem('')
        setShelf((old) => {
          const kept = offset === 0 ? [] : (old?.items ?? [])
          const known = new Set(kept.map((item) => item.id))
          const fresh = found.items.filter((item) => !known.has(item.id))
          return { items: [...kept, ...fresh], next: found.next_offset }
        })
      } catch (error) {
        if (mine === asked.current) setProblem(explain(t, error))
      }
    },
    [api, category, words, t],
  )

  useEffect(() => {
    // The state changes only when the answer arrives.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load(0)
  }, [load])

  useEffect(() => {
    api.get<Category[]>('/categories').then(setCategories, () => undefined)
  }, [api])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setWords(text.trim())
    }, 300)
    return () => {
      window.clearTimeout(timer)
    }
  }, [text])

  useEffect(() => {
    if (!shown) return
    document.title = session.shop.name
    if (opened.current) {
      window.scrollTo(0, scroll.current)
      heading.current?.focus({ preventScroll: true })
    }
    opened.current = true
    const remember = (): void => {
      scroll.current = window.scrollY
    }
    window.addEventListener('scroll', remember, { passive: true })
    return () => {
      window.removeEventListener('scroll', remember)
    }
  }, [shown, session.shop.name])

  const tops = categories.filter((one) => !categories.some((other) => other.id === one.parent_id))
  const reset = (): void => {
    setCategory(null)
    setText('')
    setWords('')
  }

  return (
    <div hidden={!shown}>
      <header className="sign">
        <h1 id={shown ? 'content' : undefined} ref={heading} tabIndex={-1}>
          {session.shop.name}
        </h1>
        <Link to={{ screen: 'settings' }} className="sign__settings">
          <Icon name="settings" />
          <span className="visually-hidden">{t.settings}</span>
        </Link>
      </header>
      <search>
        <form
          className="search"
          onSubmit={(event) => {
            event.preventDefault()
            setWords(text.trim())
            if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
          }}
        >
          <label htmlFor="search" className="visually-hidden">
            {t.search}
          </label>
          <Icon name="search" />
          <input
            id="search"
            type="search"
            name="q"
            value={text}
            maxLength={80}
            placeholder={t.search_hint}
            enterKeyHint="search"
            autoComplete="off"
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
            onChange={(event) => {
              setText(event.target.value)
            }}
          />
        </form>
        {tops.length > 1 && (
          <div className="chips" role="group" aria-label={t.categories}>
            {[{ id: null, name: t.all }, ...tops].map((one) => (
              <button
                key={one.id ?? 0}
                type="button"
                aria-pressed={category === one.id}
                onClick={() => {
                  setCategory(one.id)
                }}
              >
                {one.name}
              </button>
            ))}
          </div>
        )}
      </search>
      <p className="visually-hidden" role="status">
        {shown && shelf && (words || category !== null) ? t.found(shelf.items.length) : ''}
      </p>
      {problem ? (
        <div className="empty" role="alert">
          <p>{problem}</p>
          <button type="button" className="button" onClick={() => void load(0)}>
            {t.retry}
          </button>
        </div>
      ) : shelf?.items.length === 0 ? (
        <div className="empty">
          <h2>{t.nothing_title}</h2>
          <p>{t.nothing_text}</p>
          <button type="button" className="button" onClick={reset}>
            {t.show_all}
          </button>
        </div>
      ) : (
        <ul className="shelves" role="list" aria-busy={shelf === null}>
          {shelf === null
            ? Array.from({ length: 6 }, (_, index) => (
                <li key={index} className="good good--waiting" aria-hidden="true" />
              ))
            : shelf.items.map((item, index) => (
                <li key={item.id} className="good" style={{ '--i': index % 24 } as CSSProperties}>
                  <Link to={{ screen: 'product', id: item.id }}>
                    <span className="good__place">
                      <Photo src={item.image} size={200} eager={index < 4} />
                    </span>
                    <span className="label">
                      <span className="label__name" lang={language === 'uk' ? undefined : 'uk'}>
                        {item.name}
                      </span>
                      <Price
                        minor={item.price_minor}
                        regular={item.offers === 1 ? item.regular_minor : null}
                        from={item.price_max_minor > item.price_minor}
                      />
                      <Left inStock={item.in_stock} left={item.stock_left} />
                    </span>
                  </Link>
                </li>
              ))}
        </ul>
      )}
      {shelf?.next != null && !problem && (
        <button
          type="button"
          className="button button--quiet more"
          onClick={() => {
            if (shelf.next !== null) void load(shelf.next)
          }}
        >
          {t.more}
        </button>
      )}
    </div>
  )
}

/** Says something only when it matters. */
function Left({ inStock, left }: { inStock: boolean; left: number | null }) {
  const { t } = useShop()
  if (!inStock) return <span className="left left--none">{t.sold_out}</span>
  if (left === 1) return <span className="left">{t.last_one}</span>
  if (left !== null && left <= 3) return <span className="left">{t.few_left(left)}</span>
  return null
}
