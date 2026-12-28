# What I read about Telegram and what I had to assume

The stand-in (`standins/telegram.py`, `standins/telegram-web-app.js`) follows the public documentation of Bot API 10.5 and of
Mini Apps, as it was in December 2026.

## From the documentation

| Rule | Where it matters |
| --- | --- |
| Physical goods are paid through a payment provider, digital goods with Stars only | Virtual products are not shown |
| A `pre_checkout_query` has to be answered in 10 seconds | The shop gets a short time to confirm the hold |
| Goods are sent only after `successful_payment` | Nothing else marks an order as paid |
| An invoice link can be paid more than once | Payments have their own ledger |
| There is no method to refund a card payment | A person does it, the bot only says so |
| Amounts have a lowest and a highest limit for each currency | An order outside of them is cancelled with an explanation |
| `initData` is signed with HMAC-SHA256, with a key made from the bot's token | `identity.py` |
| The webhook sends the secret in `X-Telegram-Bot-Api-Secret-Token` | `api.py` |
| About one message a second to one chat, 20 a minute to a group, 30 a second in total. A 429 says how long to wait | `outbox.py` |
| A group that becomes a supergroup gets a new id | The managers' chat moves with it |
| Updates are kept for 24 hours | Longer silence loses messages. Payments are then visible at the provider |

The documentation does not mention payment on delivery at all. The bot offers it, because no money passes through Telegram then, but I
do not claim that a rule allows it.

## Assumed

- The exact words of errors. The bot looks at types and codes, never at the text.
- How fast a phone reports `invoiceClosed`. The Mini App shows "checking the payment" and waits for the server.
- That Telegram repeats an update which got an error. The stand-in does it at once, the real one will wait longer.
- That a link to a Mini App with `?screen=…` in a button keeps its query. The documentation shows such addresses for `web_app` buttons.

## Not checked at all

- Real payment providers, even in test mode.
- Real phones. The browser tests use Chromium and WebKit with the size and touch of a phone.
- Telegram's own look: its header, its colours, the way it draws the back button.
- VoiceOver and TalkBack. The checks are automatic (axe), with the keyboard, and of names and announcements in the markup.
