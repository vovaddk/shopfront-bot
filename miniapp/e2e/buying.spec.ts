import { expect, test } from './stage'

test('from the shelf to a delivered order', async ({ page, stage }) => {
  await stage.enter()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Комора')
  await page.getByRole('button', { name: 'Одяг' }).click()
  await expect(page.getByRole('listitem')).toHaveCount(1)
  await expect(page.getByRole('link', { name: 'Шапка «Бубон»' })).toBeVisible()
  await stage.open(await stage.hat())

  // The first offer that can be bought is chosen. A sold-out one can be looked at, not bought.
  await expect(page.getByRole('radio', { name: 'S', exact: true })).toBeChecked()
  await page.getByRole('radio', { name: /^L/ }).click()
  await expect(page.getByRole('button', { name: 'Немає' })).toHaveAttribute('aria-disabled', 'true')
  await page.getByRole('radio', { name: /^Сірий/ }).click()
  await expect(page.getByText('Останній')).toBeVisible()
  await page.getByRole('button', { name: 'До кошика' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Додано' })).toBeVisible()
  await page.getByRole('link', { name: 'Відкрити кошик' }).click()

  await expect(page.getByRole('button', { name: /^Більше/ })).toHaveAttribute(
    'aria-disabled',
    'true',
  )
  await page.getByRole('link', { name: 'Оформити' }).click()
  await page.getByRole('button', { name: 'Порахувати' }).click()
  await expect(page.getByLabel('Прізвище')).toBeFocused()
  await expect(page.getByLabel('Прізвище')).toHaveAccessibleDescription('Заповніть це поле')
  await stage.fillContact()

  await page.getByRole('radio', { name: /^Самовивіз/ }).click()
  await expect(page.getByRole('definition').last()).toHaveText('480 ₴')
  await page.getByRole('radio', { name: /^Нова пошта/ }).click()
  await expect(page.getByRole('definition').last()).toHaveText('560 ₴')
  await page.getByRole('radio', { name: /^Під час отримання/ }).click()
  await page.getByRole('button', { name: 'Замовити', exact: true }).click()

  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/^Замовлення \d+$/)
  await expect(page.getByRole('status').filter({ hasText: 'Прийнято' })).toBeVisible()
  const title = await page.getByRole('heading', { level: 1 }).innerText()
  const number = title.replace(/\D/g, '')
  await expect(page.getByRole('link', { name: 'Кошик' })).toHaveText('Кошик')

  await stage.shop({ order: { number, status: 'completed' } })
  await page.getByRole('link', { name: 'Замовлення', exact: true }).click()
  await expect(async () => {
    await page.reload()
    await expect(page.getByRole('link', { name: `№ ${number}` })).toContainText('Виконано', {
      timeout: 1000,
    })
  }).toPass()
})

test('paying by card after a declined one', async ({ page, stage }) => {
  const goods = await stage.goods('Горнятко для картки', '199.50', 2)
  await stage.toCheckout(goods)
  await stage.fillContact()
  await page.getByRole('button', { name: 'Замовити й оплатити' }).click()
  await expect(page.getByText(/^Тримаємо товар для вас до \d\d:\d\d$/)).toBeVisible()

  const pay = page.getByRole('button', { name: 'Оплатити 279,50 ₴' })
  await pay.click()
  await page.getByRole('button', { name: 'Card is declined' }).click()
  await expect(page.getByText('Оплата не пройшла')).toBeVisible()
  await pay.click()
  await page.getByRole('button', { name: 'Pay with a test card' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Прийнято' })).toBeVisible()
  await expect(pay).toBeHidden()
})

test('a new price is shown before the order and not after it', async ({ page, stage }) => {
  const goods = await stage.goods('Горнятко з новою ціною', '100.00', 5)
  await stage.toCheckout(goods)
  await stage.shop({ goods: { ...goods, price: '120.00' } })
  await stage.fillContact()
  const changes = page.getByRole('alert').filter({ hasText: 'Дещо змінилося' })
  await expect(changes).toContainText('було 100 ₴, тепер 120 ₴')
  await expect(page.getByRole('definition').last()).toHaveText('200 ₴')

  // It changes once more while the buyer reads. The shop refuses the old total, and nothing is lost.
  await stage.shop({ goods: { ...goods, price: '130.00' } })
  await page.getByRole('radio', { name: /^Під час отримання/ }).click()
  await page.getByRole('button', { name: 'Замовити', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Не вийшло' })).toContainText(
    'Ціна щойно змінилася',
  )
  await page.getByRole('link', { name: 'Повернутися до кошика' }).click()
  await page.getByRole('link', { name: 'Оформити' }).click()
  await stage.fillContact()
  await expect(page.getByRole('definition').last()).toHaveText('210 ₴')
})

test('the shop has less than the buyer wants', async ({ page, stage }) => {
  const goods = await stage.goods('Горнятко, якого мало', '100.00', 3)
  await stage.open(goods)
  await page.getByRole('button', { name: 'До кошика' }).click()
  await page.getByRole('button', { name: /^Ще один · 1/ }).click()
  await page.getByRole('button', { name: /^Ще один · 2/ }).click()
  await page.getByRole('link', { name: 'Відкрити кошик' }).click()
  await page.getByRole('link', { name: 'Оформити' }).click()
  await stage.shop({ goods: { ...goods, stock: 1 } })
  await stage.fillContact()
  await expect(page.getByRole('alert').filter({ hasText: 'лишилося 1' })).toBeVisible()
  const order = page.getByRole('button', { name: 'Замовити й оплатити' })
  await expect(order).toHaveAttribute('aria-disabled', 'true')
  await page.getByRole('button', { name: 'Залишити те, що є' }).click()
  await expect(page.getByRole('definition').last()).toHaveText('180 ₴')
  await expect(order).toHaveAttribute('aria-disabled', 'false')
})

test('a lost answer and an impatient buyer make one order', async ({ page, stage }) => {
  const goods = await stage.goods('Горнятко без відповіді', '100.00', 5)
  await stage.toCheckout(goods)
  await stage.fillContact()
  await page.getByRole('radio', { name: /^Під час отримання/ }).click()
  const made: unknown[] = []
  await page.route('**/api/orders', async (route) => {
    // The server does the work, and the network eats the answer.
    made.push(await (await route.fetch()).json())
    await route.abort()
  })
  const order = page.getByRole('button', { name: 'Замовити', exact: true })
  await order.click()
  await expect(page.getByText('Відповідь не дійшла')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Змінити адресу' })).toBeHidden()
  await expect(page.getByRole('radio', { name: 'Самовивіз' })).toBeDisabled()
  await page.unroute('**/api/orders')
  await order.click()
  await expect(page.getByRole('status').filter({ hasText: 'Прийнято' })).toBeVisible()
  expect(made).toHaveLength(1)
  expect(page.url()).toContain((made[0] as { id: string }).id)
  await page.getByRole('link', { name: 'Замовлення', exact: true }).click()
  await expect(page.getByRole('main').getByRole('listitem')).toHaveCount(1)
})

test('cancelling an unpaid order', async ({ page, stage }) => {
  const goods = await stage.goods('Горнятко, яке передумали', '100.00', 1)
  await stage.toCheckout(goods)
  await stage.fillContact()
  await page.getByRole('button', { name: 'Замовити й оплатити' }).click()
  await page.getByRole('button', { name: 'Скасувати замовлення' }).click()
  const question = page.getByRole('dialog', { name: 'Скасувати замовлення?' })
  await question.getByRole('button', { name: 'Не скасовувати' }).click()
  await expect(question).toBeHidden()
  await page.getByRole('button', { name: 'Скасувати замовлення' }).click()
  await question.getByRole('button', { name: 'Скасувати замовлення' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Скасовано' })).toBeVisible()
  await expect(page.getByRole('button', { name: /^Оплатити/ })).toBeHidden()
})

test('the cart when the shop runs out, and when it cannot be read', async ({ page, stage }) => {
  const goods = await stage.goods('Горнятко, що закінчилося', '100.00', 5)
  await stage.open(goods)
  // Two quick taps are two pieces, even if the first answer is slow.
  await page.route('**/api/cart/*', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 300))
    await route.continue()
  })
  const add = page.getByRole('button', { name: 'До кошика' })
  await add.dblclick()
  await expect(page.getByRole('button', { name: /^Ще один · 2/ })).toBeVisible()

  await page.route('**/api/cart', (route) => route.abort())
  await page.reload()
  await page.getByRole('link', { name: 'Кошик' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Магазин не відповідає')
  await page.unroute('**/api/cart')
  await stage.shop({ goods: { ...goods, stock: 0 } })
  await expect(async () => {
    await page.reload()
    await expect(page.getByText('Уже немає в продажу')).toBeVisible({ timeout: 1000 })
  }).toPass()
  await page.getByRole('button', { name: /^Прибрати/ }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Кошик порожній')
  await expect(page.getByRole('heading', { level: 1 })).toBeFocused()
})
