/** The part of `window.Telegram.WebApp` this app uses. https://core.telegram.org/bots/webapps */
interface WebApp {
  initData: string
  colorScheme: 'light' | 'dark'
  isVersionAtLeast(version: string): boolean
  ready(): void
  expand(): void
  onEvent(name: 'themeChanged', handler: () => void): void
  setHeaderColor(color: string): void
  setBackgroundColor(color: string): void
  setBottomBarColor(color: string): void
  enableClosingConfirmation(): void
  disableClosingConfirmation(): void
  openInvoice(url: string, done: (status: InvoiceStatus) => void): void
  requestWriteAccess(done: (allowed: boolean) => void): void
  BackButton: {
    show(): void
    hide(): void
    onClick(handler: () => void): void
  }
  HapticFeedback: {
    notificationOccurred(kind: 'success' | 'warning' | 'error'): void
    selectionChanged(): void
  }
}

export type InvoiceStatus = 'paid' | 'cancelled' | 'failed' | 'pending'

declare global {
  interface Window {
    Telegram?: { WebApp?: WebApp }
  }
}

const app = window.Telegram?.WebApp

/** Old Telegram versions throw on methods they do not know. */
function since(version: string): WebApp | undefined {
  return app?.isVersionAtLeast(version) ? app : undefined
}

export const initData = app?.initData ?? ''

export function start(): void {
  app?.ready()
  app?.expand()
  const prefersDark = window.matchMedia('(prefers-color-scheme: dark)')
  const paint = (): void => {
    // Outside Telegram the script reports "light" for everybody.
    const dark = initData ? app?.colorScheme === 'dark' : prefersDark.matches
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    const page = getComputedStyle(document.documentElement).getPropertyValue('--shelf').trim()
    const bar = getComputedStyle(document.documentElement).getPropertyValue('--paper').trim()
    if (!page) return
    since('6.9')?.setHeaderColor(page)
    since('6.1')?.setBackgroundColor(page)
    since('7.10')?.setBottomBarColor(bar)
  }
  paint()
  app?.onEvent('themeChanged', paint)
  prefersDark.addEventListener('change', paint)
}

/** Telegram draws its own "Back" in the header since 6.1. */
export const hasBack = since('6.1') !== undefined

export function onBack(handler: () => void): void {
  since('6.1')?.BackButton.onClick(handler)
}

export function showBack(visible: boolean): void {
  const button = since('6.1')?.BackButton
  if (visible) button?.show()
  else button?.hide()
}

export function buzz(kind: 'success' | 'warning' | 'error' | 'tick'): void {
  const haptic = since('6.1')?.HapticFeedback
  if (kind === 'tick') haptic?.selectionChanged()
  else haptic?.notificationOccurred(kind)
}

/** Ask before closing while an order is on its way. */
export function guardClosing(on: boolean): void {
  const current = since('6.2')
  if (on) current?.enableClosingConfirmation()
  else current?.disableClosingConfirmation()
}

/** What Telegram's client says about the payment. It is a hint for the screen, not a proof. */
export function openInvoice(url: string): Promise<InvoiceStatus | 'unknown'> {
  const current = since('6.1')
  return new Promise((resolve) => {
    if (current) {
      current.openInvoice(url, resolve)
    } else {
      window.open(url, '_blank', 'noopener')
      resolve('unknown') // The payment goes on in a browser, which tells us nothing.
    }
  })
}

export function askToWrite(): Promise<boolean> {
  const current = since('6.9')
  return new Promise((resolve) => {
    if (current) current.requestWriteAccess(resolve)
    else resolve(false)
  })
}
