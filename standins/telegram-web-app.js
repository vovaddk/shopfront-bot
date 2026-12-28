/*
 * Plays the part of Telegram's own script in the demo and in the browser tests: hands over the signed data, draws the
 * header with "Back" and "Close", and shows a payment window where money is a button. The server puts `SETUP` in front.
 */
;(() => {
  const { initData, dark, version } = SETUP
  const root = document.documentElement
  const listeners = {}
  const number = (text) => text.split('.').map((part) => part.padStart(4, '0')).join('.')
  const back = { handler: () => {} }

  root.style.setProperty('--tg-content-safe-area-inset-top', '48px')
  const style = document.createElement('style')
  style.textContent = `
    #tg-header { position: fixed; z-index: 100; inset: 0 0 auto; height: 48px; display: flex; align-items: center;
      padding: 0 8px; font: 600 15px system-ui; color: #fff; background: #2b5278 }
    #tg-header button { min-width: 44px; height: 44px; border: 0; background: none; color: inherit; font: inherit }
    #tg-pay { width: 320px; padding: 20px; border: 0; border-radius: 12px; font: 16px system-ui }
    #tg-pay button { display: block; width: 100%; height: 44px; margin-top: 8px; font: inherit }`

  const header = document.createElement('div')
  header.id = 'tg-header'
  header.innerHTML = '<button type="button" id="tg-back" hidden>‹ Back</button>'
  const pay = document.createElement('dialog')
  pay.id = 'tg-pay'
  pay.setAttribute('aria-label', 'Telegram payment')
  pay.innerHTML = `<b>Stand-in of Telegram’s payment window</b><p id="tg-sum"></p>
    <button value="paid">Pay with a test card</button><button value="failed">Card is declined</button>
    <button value="cancelled">Close</button>`
  document.addEventListener('DOMContentLoaded', () => {
    document.head.append(style)
    document.body.prepend(header)
    document.body.append(pay)
    header.querySelector('button').addEventListener('click', () => back.handler())
  })

  const known = (since, method) => (...given) => {
    if (number(version) < number(since)) throw new Error(`WebAppMethodUnsupported before ${since}`)
    return method(...given)
  }
  const log = (name) => (...given) => (window.telegramLog ??= []).push([name, ...given])

  window.Telegram = {
    WebApp: {
      initData,
      version,
      colorScheme: dark ? 'dark' : 'light',
      isVersionAtLeast: (wanted) => number(version) >= number(wanted),
      ready: log('ready'),
      expand: log('expand'),
      onEvent: (name, handler) => (listeners[name] ??= []).push(handler),
      setHeaderColor: known('6.1', log('setHeaderColor')),
      setBackgroundColor: known('6.1', log('setBackgroundColor')),
      setBottomBarColor: known('7.10', log('setBottomBarColor')),
      enableClosingConfirmation: known('6.2', log('enableClosingConfirmation')),
      disableClosingConfirmation: known('6.2', log('disableClosingConfirmation')),
      requestWriteAccess: known('6.9', (done) => done(window.telegramAllowsWriting ?? true)),
      openInvoice: known('6.1', async (url, done) => {
        const slug = new URL(url).pathname.split('/').pop()
        const invoice = await (await fetch(`/demo/invoice/${slug}`)).json()
        pay.querySelector('#tg-sum').textContent = `${invoice.title}: ${invoice.total}`
        pay.returnValue = ''
        for (const button of pay.querySelectorAll('button')) button.onclick = () => pay.close(button.value)
        pay.onclose = async () => {
          if (pay.returnValue !== 'paid') return done(pay.returnValue || 'cancelled')
          const answer = await (await fetch(`/demo/pay/${slug}`, { method: 'POST' })).json()
          done(answer.approved ? 'paid' : 'failed')
        }
        pay.showModal()
      }),
      BackButton: {
        show: known('6.1', () => (header.querySelector('button').hidden = false)),
        hide: known('6.1', () => (header.querySelector('button').hidden = true)),
        onClick: known('6.1', (handler) => (back.handler = handler)),
      },
      HapticFeedback: { notificationOccurred: log('haptic'), selectionChanged: log('haptic') },
    },
  }
  window.telegramTheme = (scheme) => {
    window.Telegram.WebApp.colorScheme = scheme
    for (const handler of listeners.themeChanged ?? []) handler()
  }
})()
