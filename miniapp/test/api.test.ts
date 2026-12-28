import { describe, expect, it, vi } from 'vitest'

import { Api, ApiError, LOST, type Session } from '../src/api'

const session = (token: string): Partial<Session> => ({ token })
const json = (body: unknown, status = 200): Response => Response.json(body, { status })

/** Answers one after another, and remembers what was asked. */
function server(...answers: (Response | Error)[]) {
  const asked: { path: string; token: string | null; body: string }[] = []
  const send = vi.fn((path: string, init: RequestInit) => {
    asked.push({
      path,
      token: new Headers(init.headers).get('Authorization'),
      body: typeof init.body === 'string' ? init.body : '',
    })
    const answer = answers.shift() ?? new Error('nobody expected this request')
    return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer)
  })
  return { asked, api: new Api('signed', send as unknown as typeof fetch) }
}

const code = (work: Promise<unknown>): Promise<string> =>
  work.then(
    () => 'no error',
    (error: unknown) => (error instanceof ApiError ? error.code : String(error)),
  )

describe('Api', () => {
  it('enters once for several callers', async () => {
    const { api, asked } = server(json(session('one')))
    await Promise.all([api.enter(), api.enter()])
    expect(asked).toHaveLength(1)
    expect(asked[0]?.body).toBe('{"init_data":"signed"}')
  })

  it('enters again when the session has ended, and repeats the request', async () => {
    const { api, asked } = server(
      json(session('old')),
      json({ code: 'not_allowed' }, 401),
      json(session('new')),
      json({ items: [] }),
    )
    await api.enter()
    expect(await api.call('PUT', '/cart/5', { quantity: 2 })).toEqual({ items: [] })
    expect(asked.map(({ path, token }) => [path, token])).toEqual([
      ['/api/session', null],
      ['/api/cart/5', 'Bearer old'],
      ['/api/session', 'Bearer old'],
      ['/api/cart/5', 'Bearer new'],
    ])
    expect(asked[3]?.body).toBe('{"quantity":2}')
  })

  it('says that the app has to be opened again when Telegram has signed too long ago', async () => {
    const closed = json({ code: 'not_allowed' }, 401)
    const { api } = server(closed, json({ code: 'not_allowed' }, 401))
    api.onClosed = vi.fn()
    expect(await code(api.get('/cart'))).toBe('not_allowed')
    expect(api.onClosed).toHaveBeenCalledOnce()
  })

  it('does not close the app when only the network is gone', async () => {
    const { api } = server(json({ code: 'not_allowed' }, 401), new Error('no network'))
    api.onClosed = vi.fn()
    expect(await code(api.get('/cart'))).toBe('lost')
    expect(api.onClosed).not.toHaveBeenCalled()
  })

  it('gives up when the second attempt is refused too', async () => {
    const { api, asked } = server(
      json({ code: 'not_allowed' }, 401),
      json(session('new')),
      json({ code: 'not_allowed' }, 401),
    )
    expect(await code(api.get('/orders'))).toBe('not_allowed')
    expect(asked).toHaveLength(3)
  })

  it('does not repeat a request whose answer was lost', async () => {
    const { api, asked } = server(new TypeError('Failed to fetch'))
    expect(await code(api.call('POST', '/orders', {}))).toBe(LOST)
    expect(asked).toHaveLength(1)
  })

  it.each([
    [json({ code: 'cart_empty' }, 409), 'cart_empty'],
    [new Response('<h1>Bad gateway</h1>', { status: 502 }), LOST],
    [json({ detail: 'x' }, 500), LOST],
    [json({ code: 'broken' }, 500), LOST],
    [json({ detail: 'Not Found' }, 404), 'not_found'],
  ])('tells refusals from silence', async (answer, expected) => {
    const { api } = server(answer)
    expect(await code(api.get('/x'))).toBe(expected)
  })
})
