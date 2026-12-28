export type Language = 'uk' | 'en'
export type Payment = 'card' | 'cod'

export interface Session {
  token: string
  buyer: { first_name: string; language: Language; reminders: boolean; can_message: boolean }
  shop: { name: string; currency: string; payments: Payment[] }
}

export interface Category {
  id: number
  parent_id: number
  name: string
}

export interface ProductCard {
  id: number
  name: string
  summary: string
  image: string | null
  price_minor: number
  price_max_minor: number
  regular_minor: number | null
  in_stock: boolean
  offers: number
  stock_left: number | null
}

export interface Offer {
  id: number
  options: Record<string, string>
  label: string
  price_minor: number
  regular_minor: number
  in_stock: boolean
  stock_left: number | null
  image: string | null
}

export interface Product {
  id: number
  name: string
  summary: string
  description: string
  images: string[]
  attributes: { key: string; name: string; options: { value: string; name: string }[] }[]
  offers: Offer[]
}

export interface CartItem {
  offer_id: number
  product_id: number | null
  quantity: number
  name: string
  seen_minor: number
  price_minor: number | null
  in_stock: boolean | null
  stock_left: number | null
  image: string | null
}

export interface Contact {
  first_name: string
  last_name: string
  phone: string
  city: string
  address: string
  note: string
}

export interface Line {
  offer_id: number
  name: string
  quantity: number
  unit_minor: number
  total_minor: number
}

export interface Rate {
  id: string
  label: string
  total_minor: number
}

export type Change = { offer_id: number; name: string } & (
  | { kind: 'price'; was: number; now: number }
  | { kind: 'gone' | 'out_of_stock' | 'less_stock'; available: number | null }
)

export interface Quote {
  id: string | null
  lines: Line[]
  changes: Change[]
  shipping: Rate[]
  shipping_id: string | null
  items_minor: number
  total_minor: number
  currency: string
}

export interface Order {
  id: string
  number: string | null
  stage: string
  payment: Payment
  lines: Line[]
  shipping: Rate | null
  total_minor: number
  currency: string
  created_at: string
  pay_until: string | null
  invoice_url: string | null
  rejection: { code: string } | null
  can_cancel: boolean
}

export class ApiError extends Error {
  constructor(
    readonly code: string,
    readonly details: Record<string, unknown> = {},
  ) {
    super(code)
  }
}

/** Nobody knows whether the server did the work. */
export const LOST = 'lost'

export class Api {
  private token = ''
  private entering: Promise<Session> | null = null
  /** The session has ended, and Telegram's signature is too old for a new one. */
  onClosed: () => void = () => undefined

  constructor(
    private readonly initData: string,
    private readonly send: typeof fetch = (...args) => fetch(...args),
  ) {}

  /** Exchange Telegram's signed data for a session. Several callers share one exchange. */
  enter(): Promise<Session> {
    this.entering ??= this.request<Session>('POST', '/session', { init_data: this.initData })
      .then((session) => {
        this.token = session.token
        return session
      })
      .finally(() => {
        this.entering = null
      })
    return this.entering
  }

  get<T>(path: string): Promise<T> {
    return this.call('GET', path)
  }

  async call<T>(method: string, path: string, body?: unknown): Promise<T> {
    const used = this.token
    try {
      return await this.request<T>(method, path, body)
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== 'not_allowed') throw error
      // A 401 means that nothing was done, so the same request can be sent again.
      if (this.token === used) {
        await this.enter().catch((refused: unknown) => {
          if (refused instanceof ApiError && refused.code === 'not_allowed') this.onClosed()
          throw refused
        })
      }
      return this.request<T>(method, path, body)
    }
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    let response: Response
    let data: unknown
    try {
      response = await this.send(`/api${path}`, {
        method,
        headers: {
          ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}),
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(30_000),
      })
      data = await response.json()
    } catch {
      throw new ApiError(LOST)
    }
    if (response.ok) return data as T
    const details = typeof data === 'object' && data !== null ? data : {}
    const code = 'code' in details && typeof details.code === 'string' ? details.code : ''
    if (code && code !== 'broken') throw new ApiError(code, { ...details })
    throw new ApiError(response.status === 404 ? 'not_found' : LOST)
  }
}
