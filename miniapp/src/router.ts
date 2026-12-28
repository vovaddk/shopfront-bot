import { useSyncExternalStore } from 'react'

export type Route =
  | { screen: 'catalog' | 'cart' | 'checkout' | 'orders' | 'settings' }
  | { screen: 'product'; id: number }
  | { screen: 'order'; id: string }

/**
 * The bot opens the app at `?screen=orders/…`, so the address is a query and not a path. The part
 * after `#` belongs to Telegram, which puts its launch parameters there.
 */
export function parse(search: string): Route {
  const [name = '', id = ''] = (new URLSearchParams(search).get('screen') ?? '').split('/')
  if (name === 'product' && /^\d{1,15}$/.test(id)) return { screen: 'product', id: Number(id) }
  if (name === 'orders' && /^[0-9a-f-]{36}$/.test(id)) return { screen: 'order', id }
  if (name === 'cart' || name === 'checkout' || name === 'orders' || name === 'settings') {
    return { screen: name }
  }
  return { screen: 'catalog' }
}

export function address(route: Route): string {
  if (route.screen === 'product') return `?screen=product/${route.id}`
  if (route.screen === 'order') return `?screen=orders/${route.id}`
  return `?screen=${route.screen}`
}

const listeners = new Set<() => void>()
const tell = (): void => {
  for (const listener of listeners) listener()
}
window.addEventListener('popstate', tell)

let steps = 0 // how far we can go back without leaving the app

export function go(route: Route, options: { replace?: boolean } = {}): void {
  if (address(route) === window.location.search) return
  if (options.replace) window.history.replaceState({ steps }, '', address(route))
  else window.history.pushState({ steps: ++steps }, '', address(route))
  tell()
}

export function back(): void {
  const state = window.history.state as { steps?: number } | null
  if ((state?.steps ?? 0) > 0) {
    steps = (state?.steps ?? 1) - 1
    window.history.back()
    return
  }
  const here = parse(window.location.search)
  go({ screen: here.screen === 'order' ? 'orders' : 'catalog' }, { replace: true })
}

export function useRoute(): Route {
  const search = useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => window.location.search,
  )
  return parse(search)
}
