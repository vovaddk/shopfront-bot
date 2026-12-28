# Shopfront

[![CI](https://github.com/vovaddk/shopfront-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/vovaddk/shopfront-bot/actions/workflows/ci.yml)

A Telegram bot and Mini App that sell the products of a WooCommerce shop you already have. The site stays
the only place where prices, stock and orders live.

[Українською](#українською) · MIT licence · Python, aiogram, FastAPI, PostgreSQL, TypeScript, React, a small WordPress plugin

![The Mini App in a phone, the buyer's chat and the managers' group on the demo page](docs/images/demo.png)

> **This has never run against the real Telegram.** I have no token for it and did not want to pretend. The
> Telegram side was checked against a stand-in that I wrote from the public documentation. It loses answers,
> repeats updates and says 429 on purpose. The shop side **was** checked against real WordPress with
> WooCommerce. [What I read and what I had to assume](docs/telegram.md) is written down, and there is a
> [short check](#try-it-with-your-own-bot) for your own token.
>
> This is an unofficial project. It is not connected with Telegram, WooCommerce or WordPress. The shop
> "Комора", its goods and all people in the pictures are invented.

## What it does

**For a buyer.** Browse by category, search, choose a size or colour, fill a basket, see the exact price with
delivery, pay by card in Telegram or on delivery. News about the order arrives in the chat, and a question to
the shop is just a message. English and Ukrainian, light and dark, keyboard and screen reader.

**For a manager.** New orders come to a Telegram group. One button takes an order, a reply to the message
goes to the buyer. Everything else stays in the WooCommerce admin that they already know.

**For the owner.** Install the plugin, press one button, copy four lines into the settings of the bot.

| Shelves | Product | Basket | Before the order | The order |
| --- | --- | --- | --- | --- |
| ![Shelves with price labels](docs/images/shelves.png) | ![A thermos in three colours](docs/images/product.png) | ![The basket looks like a receipt](docs/images/cart.png) | ![A price has changed, and the buyer sees it before ordering](docs/images/review.png) | ![The status is a rubber stamp](docs/images/order.png) |

## The hard part

Showing products is easy. The trouble is in what happens at the same moment, or when an answer is lost.

| Moment | What must not happen | What happens here |
| --- | --- | --- |
| WooCommerce creates the order, but its answer never arrives | A second order | The bot saves the order's key before the first request. A repeat with the same key continues the same order |
| Two buyers take the last piece | Both are promised it | WooCommerce holds the goods in one query, in the same transaction as the order. The second buyer hears "sold out" |
| MySQL undoes one of two colliding transactions, and PHP is not told | Half an order stays in the shop | The first row written is the signed key of the order. If it is gone at the end, the leftovers are removed and the order is tried again |
| The price changes after the buyer has seen the total | They pay another sum | The shop compares the total they confirmed with its own. A difference means no order and a new question |
| A manager cancels while Telegram asks "may I take the money?" | Money for a dead order | The bot asks the shop to keep the goods, then checks the order again, and only then says yes |
| The payment arrives while the unpaid order is being cancelled | Paid and cancelled, and nobody knows | The payment is always written down. If the cancellation has not reached the shop, the money wins. If it has, people are told |
| Telegram loses the answer to "send this message" | The buyer hears the same news twice, or a manager never hears about an order | Every message says beforehand which of the two is worse |
| A manager loses the role while their reply waits in the queue | A stranger writes in the shop's name | Rights are read again right before sending |
| MySQL drops the connection in the middle of an order, and a repeat overtakes it | Two orders for one key | Each attempt signs its row and trusts only its own signature |
| An old answer from the shop comes after a newer one | "Sent" turns back into "accepted" | The plugin numbers every change of an order, and old numbers are ignored |

Each row is a test that stops the program at exactly that point. Nothing there waits for lucky timing.
[How it is built and why](docs/design.md) has the details.

```
 buyer ── Mini App ──▶ API ──▶ PostgreSQL ◀── inbox ◀── Telegram
                                │      │
                     orders,    │      └── outbox ──▶ Telegram
                     one step   ▼
                     at a time  plugin in WooCommerce ── signed webhooks ("something changed") ──▶ API
```

## Security

- `initData` is checked on the server: the signature, a 15-minute age limit and the bot it was made for. It is
  exchanged for a session, of which the database keeps only a hash.
- An order of somebody else looks exactly like an order that does not exist.
- The browser sends ids and quantities. A price from it is not even accepted.
- The shop's key belongs to a WordPress user with one permission. It opens the plugin's few addresses and
  nothing else: not `wc/v3`, not customers, not orders of the site.
- Webhooks from both sides are checked before they are read. They carry ids only.
- An order becomes paid through Telegram's own `successful_payment`, or because a manager marked it so in WooCommerce.
  What the Mini App says about it changes nothing.
- Tokens and keys are kept out of the log, and a test looks for them there. Errors are logged by type and place, because
  their text can quote a phone number.
- Name, phone and address are erased here as soon as the shop has the order. `/forget` removes the rest. Records of payments
  stay with the buyer's Telegram id, because they account for money, and `/privacy` says so.
- A buyer cannot flood the shop: 20 price requests a minute, 3 unpaid orders at once, 10 unfinished orders a day, 20 messages
  an hour to the managers.

## Look at it in five minutes

You need [uv](https://docs.astral.sh/uv/), Node 22 or newer and a PostgreSQL server where you may create databases.
No Telegram, no shop, no keys.

```sh
uv sync
cd miniapp && npm ci && npm run build && cd ..
export SHOPFRONT_TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres
uv run python -m scripts.demo
```

Open <http://127.0.0.1:8090>. The left side is a phone, the right side is the buyer's chat and the managers' group.
The bot and the Mini App are the real ones. Telegram and the shop are stand-ins.

## Set it up

You need a site on https with WooCommerce 10 or newer (WordPress 6.8, PHP 8.1), PostgreSQL 16 or newer, and an
https address for the bot.

1. Zip the folder `wordpress/shopfront-bridge`, install it as a plugin, open **WooCommerce → Telegram shop**, enter
   the address of the bot. The page shows four lines, once.
2. Copy `.env.example` to `.env`. Paste the four lines, add the bot token, your own Telegram id, the database and a
   random `SHOPFRONT_TELEGRAM_SECRET`.
3. ```sh
   uv sync --no-dev
   cd miniapp && npm ci && npm run build && cd ..
   uv run --no-dev shopfront check
   uv run --no-dev shopfront run --port 8080
   ```
   `check` tries the database, Telegram and the shop, and says in plain words what is wrong.
4. Put a reverse proxy with https in front of the port. The bot sets its own webhook and menu button.
5. Add the bot to the managers' group and write `/bind` there. `/invite` in the private chat gives you a link for a
   new manager.

## Try it with your own bot

About ten minutes. Use a test shop and a new bot, so nothing can go to real buyers.

1. In [@BotFather](https://t.me/BotFather): `/newbot`, then **Payments** and a provider in **test mode**. Never use a live
   provider for this check.
2. Set it up as above. `shopfront check` should print three times `ok`.
3. Write `/start` to the bot and open the shop from the button. Your products should be there.
4. Order something with payment on delivery. The order must appear in WooCommerce and in the managers' group once.
5. Order again and pay with the test card of your provider (for Stripe `4242 4242 4242 4242`). The order must become
   *Processing* in WooCommerce.
6. Change the status in the WooCommerce admin. The news should come to the chat within a minute. How fast depends on
   how often your site runs its background jobs.
7. Reply in the group to the message about the order. The buyer must get the text.

If something differs from this, I would really like to know: please open an issue.

## What was checked

On my computer (Windows 11, Python 3.14, PHP 8.5, MariaDB 11.8, PostgreSQL 19), on 28 December 2026:

| What | Result |
| --- | --- |
| Bot and API with the stand-in Telegram and shop, real PostgreSQL | 188 tests |
| The same bot and plugin with a real WordPress 7.2 and WooCommerce 11.4.1 | 66 tests, for both ways WooCommerce stores orders |
| The oldest supported pair, WordPress 6.8 with WooCommerce 10.0.4 | the same 66 tests |
| Mini App in Chromium (Pixel 7) and WebKit (iPhone 15): the way to a paid order, lost answers, keyboard, axe in both themes, a narrow phone with large letters | 36 browser tests, 2 more are skipped in WebKit, because Safari does not reach links with Tab |
| Parts of the Mini App without a browser | 31 tests |
| ruff, mypy, ESLint, TypeScript, PHP_CodeSniffer with the WordPress standard, PHPStan | clean |

Separate AI reviewers that had not written the code also read it three times, looking for mistakes and security holes. What
they found is fixed, and most of it has tests.

**Not checked:** a real Telegram and a real payment provider, because I had no token for them. Telegram here is a stand-in
written from the documentation. Nor did I try real phones and screen readers, a busy shop with many plugins, or PHP 8.1 on
my computer: that one is left to CI.

## Known limits

- **Physical goods only.** Telegram wants digital goods to be sold for Stars. Virtual and downloadable products are
  not shown.
- Simple and variable products. A variation with "Any size" is not sold, because the bot cannot know what it is.
- Delivery inside the shop's own country, one parcel, no state or postcode fields. No coupons.
- Refunds are made by a person, in the WooCommerce admin and in the dashboard of the payment provider. Telegram has no
  way to refund a card payment from a bot.
- Photos have to be on the site itself. A shop whose photos live on another address (a CDN) needs a change in the
  security policy.
- News from the shop travels through WooCommerce's background jobs. If they stand still, the bot learns about
  changes from its own regular check, every hour by default.
- Extra charges that plugins add at the checkout appear as one line, "Other".
- A lost answer to a status message is not repeated, so in a rare case the buyer sees the new status only in the Mini
  App. I prefer that to telling them twice.
- A WordPress network (multisite) was not tried.
- One process. Two of them would not harm the data, but the limits on messages are counted in each one separately.

## Українською

Телеграм-бот і Mini App, які продають товари з наявного магазину на WooCommerce. Ціни, залишки й замовлення
живуть лише на сайті, а бот тримає копію каталогу для перегляду й перед кожним замовленням питає магазин знову.

Покупець вибирає товар, розмір чи колір, бачить точну суму з доставкою, платить карткою в Telegram або під час
отримання. Менеджер бачить нові замовлення в групі й відповідає покупцеві просто відповіддю на повідомлення.

Найбільше уваги дісталося тому, що ламається непомітно: загублена відповідь магазину не створює другого
замовлення, останній товар не продається двічі, гроші за скасоване замовлення не губляться мовчки. Кожен такий
випадок має тест, який зупиняє програму саме в ту мить.

**Чесно про перевірку:** магазинна частина перевірена на справжніх WordPress і WooCommerce, а Telegram лише на
підставному сервері, бо токена в мене немає. Як перевірити зі своїм ботом, написано [вище](#try-it-with-your-own-bot).

## Licence

[MIT](LICENSE)
