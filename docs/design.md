# How it is built and why

## Who knows what

| | Knows | Does not know |
| --- | --- | --- |
| WooCommerce | prices, stock, orders, addresses | Telegram |
| The bot's database | a copy of the catalogue, baskets, the way of each order, messages to send | addresses, once the shop has the order |
| The Mini App | what the API tells it | keys, other buyers, whether a payment is real |

The copy of the catalogue exists for speed only. It is allowed to be old, because nothing is sold from it:
the price and the stock are asked again before the order and once more inside it.

## Why a plugin

WooCommerce has a REST API, and the first plan was to use it. Three things stood in the way:

- `POST /wc/v3/orders` does not check stock and has no idempotency key. When the answer is lost, all the bot could do is
  search for "an order that looks like mine".
- Its keys are all or nothing. A key that can create orders can read every customer.
- Its webhooks carry the whole order, with the address, to whoever listens.

The plugin has a handful of addresses, a role with one permission, and one table: the bot's key for the order, the
order's id, its status and the number of its last change.

It lets WooCommerce do its own work. A basket is a real `WC_Cart`, delivery and taxes are counted by the shop's own
settings, an order is made by the ordinary checkout code, and other plugins see the hooks they expect.

## One order per tap

1. The buyer confirms a *quote*: exact lines, delivery, total. It is saved here and expires after 15 minutes.
2. `POST /orders` with the id of the quote writes an order with a new UUID. A second tap finds the same row.
3. Only then does the first request go to the shop: `PUT /orders/{uuid}`.
4. In one transaction the plugin writes the UUID, creates the order and holds the goods.
5. If no answer comes, the bot asks again with the same UUID. The plugin finds the row and goes on from where it stopped.

A *refusal* ("sold out", "the price has changed") and *no answer* are different things in the whole program. A refusal
is final. After no answer nothing is known, so the only right step is to ask again. An error 500 or a page of a firewall is also
"no answer": only a refusal in the plugin's own words counts.

### When the database undoes a transaction

Two orders at the same moment touch the same rows. MySQL and MariaDB then undo one of the two transactions as a whole.
WordPress does not notice: `$wpdb` returns `false` for one query, and the following queries are saved one by one, outside
of any transaction. The result would be an order without its key.

So the row with the key goes in first. If it is not there at the end, the transaction is gone as well. The plugin then
removes what was saved after that moment and tries again, up to five times.

A broken connection does the same and worse: WordPress opens a new one by itself, and the lock on the order's key was tied to the
old one. A repeat from the bot can then make the order first. So the row is signed with a random id of the attempt, and an attempt that
does not find its own signature cleans up after itself and steps back.

## Orders move one step at a time

`Orders.advance()` is the only place that changes an order in the shop. It takes a lease on the order, reads it, makes
**one** call, reads it again, and decides about the next one. While it waits for an answer, anybody may change the row: a buyer
cancels, a payment arrives, a manager takes the order. They only write down what they want. The next step sees it.

No transaction stays open during a call to the outside.

Which wish wins:

- Money wins over a cancellation that has not reached the shop.
- A cancellation that has reached the shop stays. The money is then written down as *late*, the managers get a message with
  the payment's number, and the buyer is told that people know about it.
- A manager who has taken the order wins over the buyer's "cancel".

## Statuses

Webhooks can come twice, late and in the wrong order, and WooCommerce drops them after several failures. So a webhook
here is only a hint, "ask about this one again". The plugin counts every change of an order's status. The bot believes
an answer only if its number is higher than the last one, and writes the message in the same transaction. One change, one
message.

What webhooks miss, a regular scan of the catalogue finds. A scan that breaks half-way deletes nothing.

## Messages

`sendMessage` has no idempotency key. If the answer is lost, nobody can tell whether the message arrived. Every message
carries its own answer to that question:

- a status for the buyer is **not repeated**: hearing it twice is worse than reading it in the Mini App;
- a new order for the managers **is repeated**, with a note that it may be the second copy: an order nobody has seen is worse.

A connection that was never opened and a 429 are no such doubt, and those messages are simply sent later. Messages for one chat keep their
order and a distance of a second, three seconds in a group. A 429 stops only the chat it was about.

A message for the managers has to reach somebody. If the group does not take it, the owners get it in private. If they do not
either, it waits and is tried again every ten minutes, and the log says so.

## Payments

`pre_checkout_query` has to be answered in ten seconds. In that time the bot

1. marks the order as "money is moving", so that a second payment and a cancellation have to wait;
2. asks the shop to hold the goods a little longer;
3. reads the order again and says yes only if it still can be paid.

If the update is handled twice, a "yes" that was given stays a "yes". Telegram may have heard it although its confirmation was
lost, so a later "no" would free an order whose money is already moving.

An order becomes paid through `successful_payment` from Telegram, or when a manager marks it as paid in WooCommerce. One invoice link can be paid twice, and
Telegram does not prevent it. The second payment goes into the ledger as a duplicate, and people are told to return it.

## The Mini App

React without a router or a state library: seven screens do not need them. Fonts are in the bundle, so it asks nobody but
its own server and the shop's photos, and the security policy allows nobody else.

It looks like a small grocery. Prices are shelf labels, the basket is a receipt with a torn edge, the status of an order is a rubber
stamp. The colours are its own in both themes, and which of the two is used follows Telegram.
