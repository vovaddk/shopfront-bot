import { type APIRequestContext, type Page, expect, test as base } from '@playwright/test'

export interface Goods {
  id: number
  name: string
  price: string
  stock: number | null
  category?: number
  photo?: string
  product_id?: number
  options?: Record<string, string>
  label?: string
}

export interface Chat {
  id: number
  text: string
  mine: boolean
}

let last = 0

/** The levers of the demo page: `scripts/demo.py`. */
export class Stage {
  readonly buyer: number
  constructor(
    readonly page: Page,
    private readonly request: APIRequestContext,
    /** Never the same twice in one run, not even after a failure. */
    worker: number,
  ) {
    this.buyer = 10_000 * (worker + 1) + ++last
  }

  /** Open the Mini App as a buyer nobody has seen before. */
  async enter(
    options: { to?: string; dark?: boolean; language?: string; telegram?: string } = {},
  ): Promise<void> {
    const query = new URLSearchParams({
      name: 'Іван',
      language: options.language ?? 'uk',
      dark: options.dark ? '1' : '',
      version: options.telegram ?? '9.5',
      to: options.to ?? '',
    })
    await this.page.goto(`/demo/enter/${this.buyer}?${query.toString()}`)
  }

  async shop(change: {
    goods?: Goods
    order?: { number: string; status: string }
    faults?: Record<string, string[]>
  }): Promise<{ orders: number }> {
    const answer = await this.request.post('/demo/shop', { data: change })
    expect(answer.ok()).toBe(true)
    return (await answer.json()) as { orders: number }
  }

  /** New goods that no other test touches. */
  async goods(name: string, price: string, stock: number | null): Promise<Goods> {
    const goods = { ...this.own(name), price, stock, photo: 'mug' }
    await this.shop({ goods })
    return goods
  }

  /** Two sizes in two colours. One is sold out, one is the last. */
  async hat(): Promise<Goods> {
    const { id, name } = this.own('Шапка «Вітрець»')
    const offers = [
      ['S', 'Червоний', 2, 'hat-red'],
      ['S', 'Сірий', 4, 'hat-grey'],
      ['L', 'Червоний', 0, 'hat-red'],
      ['L', 'Сірий', 1, 'hat-grey'],
    ] as const
    for (const [index, [size, colour, stock, photo]] of offers.entries()) {
      const options = { size, colour }
      const label = `${size}, ${colour}`
      const goods = { id: id + index, name, price: '480.00', stock, photo }
      await this.shop({ goods: { ...goods, product_id: id, options, label } })
    }
    return { id, name, price: '480.00', stock: null }
  }

  private own(name: string): { id: number; name: string } {
    return { id: this.buyer * 10 + 100_000, name: `${name} ${this.buyer}` }
  }

  async chat(): Promise<Chat[]> {
    const answer = await this.page.request.get('/demo/chats')
    return ((await answer.json()) as { buyer: Chat[] }).buyer
  }

  async open(goods: Goods): Promise<void> {
    // The bot reads new goods a moment after the shop tells about them.
    await expect(async () => {
      await this.enter()
      await this.page.getByRole('searchbox').fill(goods.name)
      await this.page.getByRole('link', { name: goods.name }).click({ timeout: 1500 })
    }).toPass()
    await expect(this.page.getByRole('heading', { level: 1 })).toHaveText(goods.name)
  }

  async fillContact(): Promise<void> {
    await this.page.getByLabel('Прізвище').fill('Дуб')
    await this.page.getByLabel('Телефон').fill('+380 50 000 00 00')
    await this.page.getByLabel('Місто або село').fill('Львів')
    await this.page.getByLabel('Адреса чи відділення').fill('Відділення 7')
    await this.page.getByRole('button', { name: 'Порахувати' }).click()
    const heading = this.page.getByRole('heading', { level: 1 })
    await expect(heading).toHaveText('Перевірте й підтвердьте')
    // The new screen takes the focus. What a test does before that would be lost.
    await expect(heading).toBeFocused()
  }

  async toCheckout(goods: Goods): Promise<void> {
    await this.open(goods)
    await this.page.getByRole('button', { name: 'До кошика' }).click()
    await this.page.getByRole('link', { name: 'Відкрити кошик' }).click()
    await this.page.getByRole('link', { name: 'Оформити' }).click()
  }
}

export const test = base.extend<{ stage: Stage }>({
  stage: async ({ page, request }, provide, info) => {
    const complaints: string[] = []
    // The browser itself reports refused and lost requests, which some tests cause on purpose.
    // The second text is what WebKit says about a request that a reload has cut off.
    const expected = /^Failed to load resource|^Fetch API cannot load .+ access control checks/
    const complain = (text: string): void => {
      if (!expected.test(text)) complaints.push(text)
    }
    page.on('pageerror', (error) => {
      complain(String(error))
    })
    page.on('console', (message) => {
      if (message.type() === 'error') complain(message.text())
    })
    await provide(new Stage(page, request, info.workerIndex))
    expect(complaints).toEqual([])
  },
})

export { expect }
