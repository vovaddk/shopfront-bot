import { expect, test } from '../e2e/stage'

const folder = '../docs/images'

test('pictures of the Mini App', async ({ page, stage }) => {
  test.slow()
  const shoot = async (name: string): Promise<void> => {
    await page.evaluate(() =>
      Promise.allSettled(document.getAnimations().map((one) => one.finished)),
    )
    await page.waitForLoadState('networkidle')
    await page.screenshot({ path: `${folder}/${name}.png` })
  }
  await page.setViewportSize({ width: 390, height: 780 })
  await stage.enter({ dark: true })
  await expect(page.getByRole('link', { name: 'Мед липовий' })).toBeVisible()
  await shoot('shelves-dark')
  await stage.enter()
  await expect(page.getByRole('link', { name: 'Мед липовий' })).toBeVisible()
  await shoot('shelves')
  await page.getByRole('link', { name: 'Термос' }).click()
  await page.getByRole('radio', { name: /^Синій/ }).click()
  await page.evaluate(() => {
    window.scrollTo(0, 0)
  })
  await shoot('product')
  await page.getByRole('button', { name: 'До кошика' }).click()
  await page.goto('/app/?screen=product/101')
  await page.getByRole('button', { name: 'До кошика' }).click()
  await page.getByRole('button', { name: /^Ще один/ }).click()
  await page.getByRole('link', { name: 'Відкрити кошик' }).click()
  await page.waitForTimeout(5500) // the message at the bottom goes away
  await shoot('cart')
  await page.getByRole('link', { name: 'Оформити' }).click()
  await page.getByRole('button', { name: 'Порахувати' }).click()
  await shoot('contact')
  await stage.shop({
    goods: { id: 101, name: 'Мед липовий, 500 г', price: '299.00', stock: 14, photo: 'honey' },
  })
  await stage.fillContact()
  await shoot('review')
  await page.getByRole('button', { name: 'Замовити й оплатити' }).click()
  await page.getByRole('button', { name: /^Оплатити \d/ }).click()
  await page.getByRole('button', { name: 'Pay with a test card' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Прийнято' })).toBeVisible()
  await shoot('order')
  await page.getByRole('link', { name: 'Замовлення', exact: true }).click()
  await expect(page.getByRole('link', { name: /№/ })).toBeVisible()
  await shoot('orders')
  await page.goto('/app/?screen=settings')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await shoot('settings')
})

test('picture of the demo page', async ({ page }) => {
  await page.setViewportSize({ width: 1310, height: 900 })
  await page.goto('/')
  const app = page.frameLocator('iframe')
  await page.getByLabel('Message from the buyer').fill('/start')
  await page.getByRole('button', { name: 'Send' }).first().click()
  await app.getByRole('link', { name: 'Горня з їжаком' }).click()
  await app.getByRole('button', { name: 'До кошика' }).click()
  await app.getByRole('link', { name: 'Відкрити кошик' }).click()
  await app.getByRole('link', { name: 'Оформити' }).click()
  await app.getByLabel('Прізвище').fill('Дуб')
  await app.getByLabel('Телефон').fill('+380 50 000 00 00')
  await app.getByLabel('Місто або село').fill('Львів')
  await app.getByLabel('Адреса чи відділення').fill('Відділення 7')
  await app.getByRole('button', { name: 'Порахувати' }).click()
  await app.getByRole('radio', { name: /^Під час отримання/ }).click()
  await app.getByRole('button', { name: 'Замовити', exact: true }).click()
  await expect(page.locator('#staff .message')).toHaveCount(2)
  await page
    .locator('#staff .message')
    .last()
    .click({ position: { x: 5, y: 5 } })
  await page.getByLabel('Message from the manager').fill('Вітаю! Відправимо завтра зранку.')
  await page.getByRole('button', { name: 'Send' }).last().click()
  await expect(page.locator('#buyer')).toContainText('Відправимо завтра')
  await page.evaluate(() => {
    window.scrollTo(0, 0)
  })
  await page.screenshot({ path: `${folder}/demo.png`, fullPage: true })
})
