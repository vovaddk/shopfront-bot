import { useEffect, useState } from 'react'

import { ApiError, type Offer, type Product } from '../api'
import { explain, limit, useShop } from '../shop'
import { buzz } from '../telegram'
import { Empty, Link, Photo, Price, Title } from '../ui'

export function ProductScreen({ id }: { id: number }) {
  const { api, t, cart, put, say } = useShop()
  const [product, setProduct] = useState<Product | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [chosen, setChosen] = useState<Record<string, string>>({})

  useEffect(() => {
    let here = true
    api.get<Product>(`/products/${id}`).then(
      (found) => {
        if (!here) return
        setProduct(found)
        const first = found.offers.find((offer) => offer.in_stock) ?? found.offers[0]
        setChosen(first ? first.options : {})
      },
      (error: unknown) => {
        if (here) setProblem(error instanceof ApiError ? error.code : 'other')
      },
    )
    return () => {
      here = false
    }
  }, [api, id])

  if (problem === 'not_found') {
    return (
      <Empty title={t.gone_title} text={t.gone_text}>
        <Link to={{ screen: 'catalog' }} className="button">
          {t.to_shelves}
        </Link>
      </Empty>
    )
  }
  if (problem) return <Empty title={t.offline_title} text={t.errors[problem] ?? t.offline_text} />
  if (!product) {
    return (
      <p className="empty" role="status">
        {t.loading}
      </p>
    )
  }

  const offer = product.offers.find((one) => matches(one, chosen))
  const images = [...new Set([...(offer?.image ? [offer.image] : []), ...product.images])]
  const inCart = cart?.find((item) => item.offer_id === offer?.id)?.quantity ?? 0
  const most = offer ? limit(offer) : 0

  const add = async (): Promise<void> => {
    if (!offer) return
    if (most === 0) {
      say(t.sold_out)
      return
    }
    try {
      const added = await put(offer.id, (now) => Math.max(now, Math.min(now + 1, most)))
      buzz(added ? 'success' : 'warning')
      say(added ? t.added : t.all_taken)
    } catch (error) {
      buzz('error')
      say(explain(t, error))
    }
  }

  return (
    <article className="product">
      <Gallery key={images[0] ?? ''} images={images} />
      <div className="paper">
        <Title>{product.name}</Title>
        {product.summary && <p className="product__summary">{product.summary}</p>}
        {offer && (
          <div className="product__price" aria-live="polite" aria-atomic="true">
            <Price minor={offer.price_minor} regular={offer.regular_minor} />
            <p className={most === 0 ? 'left left--none' : 'left'}>{stock(offer)}</p>
          </div>
        )}
        {product.attributes.map((attribute) => (
          <fieldset key={attribute.key} className="options">
            <legend>{attribute.name}</legend>
            {attribute.options.map((option) => {
              const next = pick(product.offers, chosen, attribute.key, option.value)
              const available = next?.in_stock ?? false
              const field = `${attribute.key}:${option.value}`
              return (
                <div key={option.value}>
                  <input
                    type="radio"
                    id={field}
                    name={attribute.key}
                    value={option.value}
                    checked={chosen[attribute.key] === option.value}
                    onChange={() => {
                      buzz('tick')
                      if (next) setChosen(next.options)
                    }}
                  />
                  <label htmlFor={field}>
                    {option.name}
                    {!available && <span className="visually-hidden"> ({t.no_such_option})</span>}
                  </label>
                </div>
              )
            })}
          </fieldset>
        ))}
        {product.description && <p className="product__text">{product.description}</p>}
      </div>
      <div className="action">
        {inCart > 0 && (
          <Link to={{ screen: 'cart' }} className="button button--quiet">
            {t.open_cart}
          </Link>
        )}
        <button
          type="button"
          className="button"
          aria-disabled={inCart >= most}
          onClick={() => void add()}
        >
          {most === 0 ? t.sold_out : inCart > 0 ? `${t.one_more} · ${inCart}` : t.to_cart}
        </button>
      </div>
    </article>
  )

  function stock(one: Offer): string {
    if (!one.in_stock) return t.sold_out
    if (one.stock_left === 1) return t.last_one
    if (one.stock_left !== null && one.stock_left <= 3) return t.few_left(one.stock_left)
    return t.in_stock
  }
}

function matches(offer: Offer, chosen: Record<string, string>): boolean {
  return Object.entries(offer.options).every(([key, value]) => chosen[key] === value)
}

/** The offer after a tap on an option: with the other options kept if such an offer exists. */
export function pick(
  offers: Offer[],
  chosen: Record<string, string>,
  key: string,
  value: string,
): Offer | undefined {
  const exact = offers.find((offer) => matches(offer, { ...chosen, [key]: value }))
  if (exact) return exact
  const close = offers.filter((offer) => offer.options[key] === value)
  return close.find((offer) => offer.in_stock) ?? close[0]
}

function Gallery({ images }: { images: string[] }) {
  const { t } = useShop()
  if (images.length <= 1) {
    return (
      <div className="gallery">
        <Photo src={images[0] ?? null} size={400} eager />
      </div>
    )
  }
  return (
    // The keyboard scrolls a region only when it can be focused.
    // eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex
    <div className="gallery" role="region" aria-label={t.photos} tabIndex={0}>
      {images.map((image, index) => (
        <Photo
          key={image}
          src={image}
          alt={t.photo(index + 1, images.length)}
          size={400}
          eager={index === 0}
        />
      ))}
    </div>
  )
}
