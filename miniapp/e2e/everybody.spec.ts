import AxeBuilder from '@axe-core/playwright'
import type { Page } from '@playwright/test'

import { type Stage, expect, test } from './stage'

const RULES = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']

async function check(page: Page, screen: string): Promise<void> {
  await page.evaluate(() => Promise.allSettled(document.getAnimations().map((one) => one.finished)))
  const found = await new AxeBuilder({ page }).withTags(RULES).analyze()
  const problems = found.violations.map(
    (one) => `${screen}: ${one.id}: ${one.nodes.map((node) => node.html).join(' | ')}`,
  )
  expect(problems).toEqual([])
  const wide = await page.evaluate(() => {
    const { scrollWidth, clientWidth } = document.documentElement
    if (scrollWidth <= clientWidth) return []
    return [...document.body.querySelectorAll('*')]
      .filter((one) => one.getBoundingClientRect().right > clientWidth)
      .map((one) => one.outerHTML.slice(0, 120))
  })
  expect(wide, `${screen} is wider than the phone`).toEqual([])
}

/** Shows every screen in turn. */
async function tour(page: Page, stage: Stage, look: (screen: string) => Promise<void>) {
  const heading = page.getByRole('heading', { level: 1 })
  await expect(page.getByRole('link', { name: 'Мед липовий' })).toBeVisible()
  await look('shelves')
  await page.getByRole('searchbox').fill('щось дивне')
  await expect(page.getByText('На полиці порожньо')).toBeVisible()
  await look('nothing found')
  await page.getByRole('button', { name: 'Показати все' }).click()
  await page.getByRole('link', { name: 'Термос' }).click()
  await expect(heading).toHaveText('Термос «Говерла», 1 л')
  await look('product')
  await page.getByRole('button', { name: 'До кошика' }).click()
  await page.getByRole('link', { name: 'Відкрити кошик' }).click()
  await expect(heading).toHaveText('Кошик')
  await look('cart')
  await page.getByRole('link', { name: 'Оформити' }).click()
  await page.getByRole('button', { name: 'Порахувати' }).click()
  await look('contact with mistakes')
  await stage.fillContact()
  await look('review')
  await page.getByRole('button', { name: 'Замовити й оплатити' }).click()
  await expect(page.getByRole('button', { name: /^Оплатити/ })).toHaveAttribute(
    'aria-disabled',
    'false',
  )
  await look('order')
  await page.getByRole('link', { name: 'Замовлення', exact: true }).click()
  await expect(heading).toHaveText('Замовлення')
  await look('orders')
  // Give the goods back to the other tests.
  await page.getByRole('main').getByRole('link').first().click()
  await page.getByRole('button', { name: 'Скасувати замовлення' }).click()
  await look('question')
  await page.getByRole('dialog').getByRole('button', { name: 'Скасувати замовлення' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Скасовано' })).toBeVisible()
  await page.getByRole('link', { name: 'Полиці' }).click()
  await page.getByRole('link', { name: 'Налаштування' }).click()
  await expect(heading).toHaveText('Налаштування')
  await look('settings')
}

for (const dark of [false, true]) {
  test(`every screen passes axe, ${dark ? 'dark' : 'light'}`, async ({ page, stage }) => {
    test.slow()
    await stage.enter({ dark })
    await tour(page, stage, (screen) => check(page, screen))
  })
}

test('a narrow phone with large letters', async ({ page, stage }) => {
  test.slow()
  await page.setViewportSize({ width: 320, height: 640 })
  await stage.enter()
  await page.addStyleTag({ content: 'html { font-size: 1.4rem !important }' })
  await tour(page, stage, (screen) => check(page, screen))
})

test('keyboard and focus', async ({ page, stage, browserName }) => {
  test.skip(browserName === 'webkit', 'Safari does not move to links with Tab by default')
  await stage.enter()
  await expect(page.getByRole('link', { name: 'Мед липовий' })).toBeVisible()
  const honey = page.getByRole('link', { name: 'Мед липовий' })
  for (let i = 0; i < 20; i++) {
    await page.keyboard.press('Tab')
    if (await honey.evaluate((link) => link === document.activeElement)) break
  }
  await expect(honey).toBeFocused()
  await page.keyboard.press('Enter')
  // A screen reader hears the name of the new screen.
  await expect(page.getByRole('heading', { level: 1 })).toBeFocused()
  await expect(page).toHaveTitle('Мед липовий, 500 г')
  await page.getByRole('button', { name: 'До кошика' }).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('status').filter({ hasText: 'Додано' })).toBeVisible()
})

test('the keyboard stays in the list of deliveries', async ({ page, stage }) => {
  const goods = await stage.goods('Горнятко для клавіатури', '100.00', 5)
  await stage.toCheckout(goods)
  await stage.fillContact()
  const post = page.getByRole('radio', { name: /^Нова пошта/ })
  await post.focus()
  await page.keyboard.press('ArrowDown')
  await expect(page.getByRole('definition').last()).toHaveText('100 ₴')
  const pickup = page.getByRole('radio', { name: /^Самовивіз/ })
  await expect(pickup).toBeChecked()
  await expect(pickup).toBeFocused()
  await page.keyboard.press('ArrowUp')
  await expect(page.getByRole('definition').last()).toHaveText('180 ₴')
  await expect(post).toBeFocused()
})

test('nothing with the focus hides behind the bars', async ({ page, stage, browserName }) => {
  test.skip(browserName === 'webkit', 'Safari does not move to links with Tab by default')
  await stage.enter()
  await expect(page.getByRole('link', { name: 'Мед липовий' })).toBeVisible()
  for (let i = 0; i < 16; i++) {
    await page.keyboard.press('Tab')
    const hidden = await page.evaluate(() => {
      const bar = document.querySelector('.tabs')
      const one = document.activeElement
      if (!bar || !one || bar.contains(one)) return false
      return one.getBoundingClientRect().top >= bar.getBoundingClientRect().top
    })
    expect(hidden, `stop ${i}`).toBe(false)
  }
})

test('a session that has ended for good', async ({ page, stage }) => {
  await stage.enter()
  await expect(page.getByRole('link', { name: 'Мед липовий' })).toBeVisible()
  await page.route('**/api/**', (route) =>
    route.fulfill({ status: 401, json: { code: 'not_allowed' } }),
  )
  await page.getByRole('link', { name: 'Мед липовий' }).click()
  await expect(page.getByRole('alert')).toContainText('Відкрийте магазин у Telegram')
})

test('back returns to the same place on the shelves', async ({ page, stage }) => {
  await stage.enter()
  const last = page.locator('.shelves a').nth(9)
  await last.scrollIntoViewIfNeeded()
  const name = await last.locator('.label__name').innerText()
  const before = await page.evaluate(() => window.scrollY)
  expect(before).toBeGreaterThan(200)
  await last.click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(name)
  await page.locator('#tg-back').click()
  await expect(last).toBeVisible()
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(before - 60)
  await expect(page.locator('#tg-back')).toBeHidden()
})

test('English, and a theme that changes on the way', async ({ page, stage }) => {
  await stage.enter({ language: 'en', to: '?screen=settings' })
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Settings')
  await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  await page.evaluate(() => {
    ;(window as unknown as { telegramTheme: (name: string) => void }).telegramTheme('dark')
  })
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.getByRole('radio', { name: /^Українська/ }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Налаштування')
  await page.reload()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Налаштування')
})

test('reminders need consent and a right to write', async ({ page, stage }) => {
  await stage.enter({ to: '?screen=settings' })
  const reminders = page.getByRole('switch', { name: 'Нагадати про забутий кошик' })
  await expect(reminders).not.toBeChecked()
  const allow = (yes: boolean) =>
    page.evaluate((value) => {
      ;(window as unknown as { telegramAllowsWriting: boolean }).telegramAllowsWriting = value
    }, yes)
  await allow(false)
  await reminders.click()
  await expect(page.getByText('Без дозволу писати вам')).toBeVisible()
  await expect(reminders).not.toBeChecked()
  await allow(true)
  await reminders.click()
  await expect(reminders).toBeChecked()
  await page.reload()
  await expect(reminders).toBeChecked()
})

test('an old Telegram that knows few methods', async ({ page, stage }) => {
  await stage.enter({ telegram: '6.0' })
  await page.getByRole('link', { name: 'Мед липовий' }).click()
  await page.getByRole('button', { name: 'До кошика' }).click()
  await page.getByRole('button', { name: 'Назад' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Комора')
})

test('outside of Telegram', async ({ page }) => {
  await page.route('**/telegram-web-app.js', (route) => route.abort())
  await page.goto('/app/')
  await expect(page.getByRole('alert')).toContainText(/Telegram/)
})
