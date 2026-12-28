"""Everything the bot says, in both languages."""

from html import escape
from typing import Any

TEXTS: dict[str, dict[str, str]] = {
    "uk": {
        "start": "Вітаємо у магазині <b>{shop}</b>. Каталог, кошик і замовлення відкриваються"
        " кнопкою нижче. Сюди приходитимуть статуси ваших замовлень.",
        "open_shop": "Відкрити магазин",
        "open_order": "Замовлення",
        "pay": "Оплатити {total}",
        "help": "/start: відкрити магазин\n/orders: ваші замовлення\n/terms: умови\n"
        "/privacy: які дані ми зберігаємо\n/forget: видалити мої дані\n\n"
        "Питання про замовлення: дайте відповідь на повідомлення про нього.",
        "orders_none": "У вас ще немає замовлень.",
        "orders_title": "Останні замовлення:",
        "terms": "Продавець: <b>{shop}</b>, {url}. Товари, ціни, доставку й повернення визначає"
        " магазин. Оплату карткою проводить платіжний постачальник, Telegram у ній участі не бере."
        " Щоб повернути товар або гроші, дайте відповідь на повідомлення про замовлення.",
        "privacy": "Бот зберігає: ваш ідентифікатор Telegram та ім'я, кошик, перелік замовлень"
        " і суми оплат. Ім'я, телефон та адреса доставки передаються магазину, після цього бот їх"
        " стирає. Дані картки бот не бачить.\n\nНагадування про кошик приходять, лише якщо ви самі"
        " їх увімкнули.\n\n/forget видаляє ваші дані з бота. Замовлення залишаються в магазині."
        " У боті лишаються тільки записи про оплати з вашим ідентифікатором, бо це облік грошей,"
        " і позначка, якщо магазин закрив вам доступ.",
        "forget_ask": "Видалити ваш кошик, історію та налаштування з бота? Замовлення в магазині"
        " залишаться.",
        "forget_yes": "Так, видалити",
        "forget_done": "Готово: кошик, історію та налаштування видалено. Що ще лишається й чому,"
        " написано в /privacy.",
        "forget_open": "Є незавершене замовлення. Спершу дочекайтеся його або скасуйте, інакше ми"
        " не зможемо повідомити вам про нього.",
        "order_accepted": "Замовлення <b>№{number}</b> прийнято: {total}, оплата при отриманні."
        "\n\n{lines}\n\nМи напишемо, коли його статус зміниться.",
        "order_please_pay": "Замовлення <b>№{number}</b> чекає на оплату: {total}."
        "\n\n{lines}\n\nТовар відкладено на {minutes} хв.",
        "order_paid": "Оплату {total} за замовлення <b>№{number}</b> отримано. Дякуємо! Ми напишемо,"
        " коли воно вирушить.",
        "order_status": "Замовлення <b>№{number}</b>: {status}.",
        "order_money_problem": "Ми отримали вашу оплату {total}, але замовлення <b>№{number}</b>"
        " не може її прийняти. Магазин уже знає про це й поверне гроші або відновить замовлення.",
        "order_not_cancelled": "Замовлення <b>№{number}</b> вже не можна скасувати: магазин почав"
        " його виконувати. Щоб домовитися, дайте відповідь на це повідомлення.",
        "order_unpayable": "Замовлення <b>№{number}</b> скасовано: оплату карткою для нього провести"
        " не вдалося. Гроші не списано, магазин про це знає. Спробуйте іншу оплату або дайте"
        " відповідь на це повідомлення.",
        "status_on-hold": "призупинено, магазин уточнює деталі",
        "status_processing": "готуємо до відправлення",
        "status_completed": "виконано. Дякуємо за покупку",
        "status_cancelled": "скасовано",
        "status_refunded": "гроші повернено",
        "status_failed": "оплата не пройшла",
        "reminder": "У вашому кошику ще є товари:\n\n{lines}\n\nЦіни й наявність перевіримо, коли"
        " оформлюватимете.",
        "reminder_stop": "Не нагадувати",
        "reminder_stopped": "Нагадувань більше не буде.",
        "from_shop": "<b>{shop}</b>, замовлення №{number}:\n\n{text}",
        "to_shop_sent": "Передано магазину.",
        "to_shop_later": "Забагато повідомлень за годину. Напишіть, будь ласка, трохи згодом.",
        "to_shop_closed": "Магазин не приймає від вас повідомлень.",
        "to_shop_which": "Щоб написати магазину, дайте відповідь на повідомлення про замовлення.",
        "text_only": "Поки що можна передати лише текст, до 3000 символів.",
        "pay_no_order": "Це замовлення не ваше або його вже немає.",
        "pay_already_paid": "Це замовлення вже оплачено.",
        "pay_not_payable": "Замовлення скасовано або товар уже закінчився. Гроші не списано.",
        "pay_wrong_amount": "Сума замовлення змінилася. Відкрийте його в магазині ще раз.",
        "pay_payment_in_progress": "Оплата цього замовлення вже триває. Спробуйте за хвилину.",
        "pay_shop_silent": "Магазин зараз не відповідає. Гроші не списано, спробуйте за хвилину.",
    },
    "en": {
        "start": "Welcome to <b>{shop}</b>. The catalogue, your cart and your orders open with the"
        " button below. Order updates will arrive in this chat.",
        "open_shop": "Open the shop",
        "open_order": "Order",
        "pay": "Pay {total}",
        "help": "/start: open the shop\n/orders: your orders\n/terms: terms\n"
        "/privacy: what we store\n/forget: delete my data\n\n"
        "To ask about an order, reply to a message about it.",
        "orders_none": "You have no orders yet.",
        "orders_title": "Recent orders:",
        "terms": "Seller: <b>{shop}</b>, {url}. The shop decides about goods, prices, delivery and"
        " returns. Card payments are handled by the payment provider; Telegram takes no part in"
        " them. To return goods or get a refund, reply to a message about the order.",
        "privacy": "The bot stores: your Telegram id and first name, your cart, a list of your"
        " orders and the amounts paid. Your name, phone and delivery address go to the shop, and"
        " the bot then erases them. The bot never sees card details.\n\nCart reminders come only if"
        " you turned them on.\n\n/forget deletes your data from the bot. Orders stay in the shop."
        " The bot keeps only records of payments with your id, because they account for money, and"
        " a mark if the shop has closed your access.",
        "forget_ask": "Delete your cart, history and settings from the bot? Your orders stay in the"
        " shop.",
        "forget_yes": "Yes, delete",
        "forget_done": "Done: your cart, history and settings are deleted. /privacy says what is"
        " still kept and why.",
        "forget_open": "You have an unfinished order. Wait for it or cancel it first, otherwise we"
        " could not tell you about it.",
        "order_accepted": "Order <b>#{number}</b> is accepted: {total}, paid on delivery."
        "\n\n{lines}\n\nWe will write when its status changes.",
        "order_please_pay": "Order <b>#{number}</b> is waiting for payment: {total}."
        "\n\n{lines}\n\nThe goods are kept for you for {minutes} min.",
        "order_paid": "We received {total} for order <b>#{number}</b>. Thank you! We will write when"
        " it is on its way.",
        "order_status": "Order <b>#{number}</b>: {status}.",
        "order_money_problem": "We received your payment of {total}, but order <b>#{number}</b>"
        " cannot take it. The shop already knows and will return the money or restore the order.",
        "order_not_cancelled": "Order <b>#{number}</b> can no longer be cancelled: the shop has"
        " started on it. Reply to this message to talk to the shop.",
        "order_unpayable": "Order <b>#{number}</b> is cancelled: it could not be paid by card. You"
        " were not charged, and the shop knows. Try another way to pay, or reply to this message.",
        "status_on-hold": "on hold, the shop is checking the details",
        "status_processing": "being prepared",
        "status_completed": "completed. Thank you for your purchase",
        "status_cancelled": "cancelled",
        "status_refunded": "refunded",
        "status_failed": "the payment failed",
        "reminder": "There are still things in your cart:\n\n{lines}\n\nWe will check prices and"
        " stock when you order.",
        "reminder_stop": "Stop reminders",
        "reminder_stopped": "No more reminders.",
        "from_shop": "<b>{shop}</b>, order #{number}:\n\n{text}",
        "to_shop_sent": "Passed on to the shop.",
        "to_shop_later": "That is a lot of messages for one hour. Please write a little later.",
        "to_shop_closed": "The shop does not take messages from you.",
        "to_shop_which": "To write to the shop, reply to a message about your order.",
        "text_only": "Only text can be passed on for now, up to 3000 characters.",
        "pay_no_order": "This order is not yours, or it no longer exists.",
        "pay_already_paid": "This order is already paid.",
        "pay_not_payable": "The order was cancelled or the goods are gone. You were not charged.",
        "pay_wrong_amount": "The total has changed. Please open the order in the shop again.",
        "pay_payment_in_progress": "A payment for this order is already running. Try in a minute.",
        "pay_shop_silent": "The shop does not answer. You were not charged, try in a minute.",
    },
}

# The staff chat speaks the language of the shop's settings.
STAFF: dict[str, dict[str, str]] = {
    "uk": {
        "new_order": "🧾 <b>Нове замовлення №{number}</b>\n{payment}, {total}\n\n{lines}\n\n"
        "Покупець: {buyer}. Щоб написати, дайте відповідь на це повідомлення.",
        "card": "Оплачено карткою",
        "cod": "Оплата при отриманні",
        "repeat": "(повтор: Telegram не підтвердив попереднє повідомлення)\n",
        "take": "Беру в роботу",
        "open": "Відкрити в WooCommerce",
        "taken": "№{number} бере в роботу {name}.",
        "taken_already": "Це замовлення вже взяли.",
        "cancelling": "Покупець уже скасовує це замовлення.",
        "closed": "Це замовлення вже закрите.",
        "no_rights": "Ви не менеджер цього магазину.",
        "buyer_says": "💬 №{number}, {buyer}:\n\n{text}",
        "reply_failed": "Покупець не отримав повідомлення щодо №{number}: бот не може йому писати.",
        "reply_unknown": "Невідомо, чи дійшло повідомлення щодо №{number}: Telegram не відповів."
        " Бот його не повторює, щоб не надіслати двічі.",
        "problem_duplicate": "⚠️ <b>Зайва оплата</b> {total}, замовлення №{number}. Його вже"
        " оплачено раніше. Поверніть гроші в кабінеті платіжного постачальника.",
        "problem_late": "⚠️ <b>Оплата скасованого замовлення</b> №{number}, {total}. Поверніть гроші"
        " в кабінеті платіжного постачальника або відновіть замовлення.",
        "problem_mismatch": "⚠️ <b>Сума оплати не збігається</b>: {total}, замовлення №{number}."
        " Перевірте його вручну.",
        "problem_unknown_order": "⚠️ <b>Оплата без замовлення</b>: {total}. Запис оплати {payment}.",
        "unpayable": "⚠️ Замовлення №{number} скасовано: Telegram не може прийняти за нього оплату"
        " ({why}). Якщо так із кожним замовленням, перевірте платіжного постачальника.",
        "stuck_order": "⚠️ Магазин понад 10 хвилин не підтверджує нове замовлення ({order}…). Бот"
        " пробує далі. Перевірте, чи працює сайт і чи ввімкнено плагін: shopfront check.",
        "stuck_payment": "⚠️ Замовлення №{number} оплачено, але магазин понад 10 хвилин цього не"
        " записує. Бот пробує далі. Перевірте, чи працює сайт і чи ввімкнено плагін.",
        "deleted": "⚠️ Замовлення №{number} видалено в WooCommerce. Покупець про це не знає.",
        "bound": "Нові замовлення приходитимуть у цей чат. Дані покупців видно всім його учасникам.",
        "unbound": "Цей чат більше не отримує замовлень.",
        "owner_only": "Це може зробити лише власник магазину.",
        "bind_group": "Додайте бота в групу менеджерів і надішліть /bind там.",
        "invite": "Одноразове посилання для нового менеджера, діє 24 години:\n{url}",
        "joined": "{name} тепер менеджер магазину.",
        "welcome": "Тепер ви менеджер. Відповідайте на повідомлення про замовлення в спільному чаті.",
        "bad_invite": "Посилання вже використане або застаріле.",
        "staff_list": "Менеджери магазину. Натисніть, щоб забрати права:",
        "staff_none": "Менеджерів ще немає. Запросіть через /invite.",
        "removed": "{name} більше не менеджер.",
        "webhooks_off": "⚠️ WooCommerce більше не надсилає сповіщень боту. Увімкніть вебхуки в"
        " WooCommerce → Налаштування → Додатково → Вебхуки. Доти зміни приходять лише зі звіркою.",
    },
    "en": {
        "new_order": "🧾 <b>New order #{number}</b>\n{payment}, {total}\n\n{lines}\n\n"
        "Buyer: {buyer}. Reply to this message to write to them.",
        "card": "Paid by card",
        "cod": "Cash on delivery",
        "repeat": "(repeated: Telegram did not confirm the previous message)\n",
        "take": "I'll take it",
        "open": "Open in WooCommerce",
        "taken": "#{number} is taken by {name}.",
        "taken_already": "Somebody has already taken this order.",
        "cancelling": "The buyer is already cancelling this order.",
        "closed": "This order is already closed.",
        "no_rights": "You are not a manager of this shop.",
        "buyer_says": "💬 #{number}, {buyer}:\n\n{text}",
        "reply_failed": "The buyer did not get the message about #{number}: the bot may not write to"
        " them.",
        "reply_unknown": "Nobody knows whether the message about #{number} arrived: Telegram did not"
        " answer. The bot does not repeat it, so that it cannot arrive twice.",
        "problem_duplicate": "⚠️ <b>Paid twice</b>: {total}, order #{number} was already paid."
        " Return the money in the payment provider's dashboard.",
        "problem_late": "⚠️ <b>A cancelled order was paid</b>: #{number}, {total}. Return the money in"
        " the payment provider's dashboard, or restore the order.",
        "problem_mismatch": "⚠️ <b>Wrong amount paid</b>: {total}, order #{number}. Please check it.",
        "problem_unknown_order": "⚠️ <b>A payment without an order</b>: {total}. Payment record"
        " {payment}.",
        "unpayable": "⚠️ Order #{number} is cancelled: Telegram cannot take a payment for it"
        " ({why}). If this happens to every order, check the payment provider.",
        "stuck_order": "⚠️ For more than 10 minutes the shop has not confirmed a new order"
        " ({order}…). The bot keeps trying. Check the site and the plugin: shopfront check.",
        "stuck_payment": "⚠️ Order #{number} is paid, but for more than 10 minutes the shop has not"
        " written it down. The bot keeps trying. Check the site and the plugin.",
        "deleted": "⚠️ Order #{number} was deleted in WooCommerce. The buyer does not know.",
        "bound": "New orders will arrive in this chat. All its members see the buyers' messages.",
        "unbound": "This chat no longer receives orders.",
        "owner_only": "Only the owner of the shop can do this.",
        "bind_group": "Add the bot to the managers' group and send /bind there.",
        "invite": "A link for one new manager. It works once, for 24 hours:\n{url}",
        "joined": "{name} is now a manager of the shop.",
        "welcome": "You are now a manager. Reply to order messages in the shared chat.",
        "bad_invite": "This link was already used, or it is too old.",
        "staff_list": "Managers of the shop. Press a name to take the rights away:",
        "staff_none": "There are no managers yet. Invite one with /invite.",
        "removed": "{name} is no longer a manager.",
        "webhooks_off": "⚠️ WooCommerce has stopped notifying the bot. Turn the webhooks on in"
        " WooCommerce → Settings → Advanced → Webhooks. Until then changes arrive only with the"
        " regular check.",
    },
}


def text(language: str, key: str, **values: Any) -> str:
    return _fill(TEXTS[language][key], values)


def staff_text(language: str, key: str, **values: Any) -> str:
    return _fill(STAFF[language][key], values)


def _fill(template: str, values: dict[str, Any]) -> str:
    # Names, product titles and messages come from strangers, and the bot speaks HTML.
    return template.format(**{k: escape(str(v), quote=False) for k, v in values.items()})
