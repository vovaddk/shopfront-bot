"""Messages: once, in order, to the right chat, and honest when nobody knows."""

import asyncio

import pytest

from shopfront import reminders
from standins.telegram import Person
from tests.conftest import OWNER, STAFF_CHAT, World

MARKO = Person(1001, "Марко")
MANAGER = Person(901, "Павло")
IRYNA = Person(1002, "Ірина")


async def state(world: World, text: str) -> list[str]:
    rows = await world.rows(
        "select state from outbox where payload ->> 'text' like $1 order by id", f"%{text}%"
    )
    return [row["state"] for row in rows]


async def test_status_is_not_repeated_when_telegram_loses_the_answer(world: World) -> None:
    order = await world.order(MARKO)
    await world.settle()
    world.telegram.faults.fail("sendMessage", "lost")
    await world.shop.set_status(order["id"], "completed")
    for _ in range(3):
        await world.settle()
        await world.skip_waiting()
    assert len(world.about(MARKO.id, "виконано")) == 1
    assert await state(world, "виконано") == ["doubtful"]


async def test_new_order_is_repeated_and_says_so(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    # The buyer's message goes first, so the second answer is the one about the staff.
    assert await world.service.outbox.run_once()
    world.telegram.faults.fail("sendMessage", "lost")
    await world.settle()
    await world.skip_waiting()
    await world.settle()
    seen = world.about(STAFF_CHAT, "Нове замовлення")
    assert len(seen) == 2
    assert "повтор" not in seen[0].text
    assert "повтор" in seen[1].text


async def test_too_many_requests_is_not_a_doubt(world: World) -> None:
    await world.order(MARKO)
    await world.order(IRYNA)
    world.telegram.flood.append(1)
    assert await world.service.outbox.run_once()
    assert await world.service.outbox.run_once(), "only the busy chat waits"
    assert await world.sql("select count(*) from outbox where state = 'sent'") == 1
    await world.skip_waiting()
    await world.settle()
    for person in (MARKO, IRYNA):
        assert len(world.about(person.id, "прийнято")) == 1


async def test_two_busy_chats_mean_that_the_bot_is_too_fast(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.order(IRYNA)
    world.telegram.flood.extend([1, 1])
    assert await world.service.outbox.run_once()
    assert await world.service.outbox.run_once()
    assert not await world.service.outbox.run_once(), "now everybody waits"
    await asyncio.sleep(1.05)
    await world.skip_waiting()
    await world.settle()
    assert len(world.about(STAFF_CHAT, "Нове замовлення")) == 2


async def test_messages_to_one_chat_keep_a_distance(world: World) -> None:
    world.service.outbox.chat_pause = 1.0
    await world.telegram.say(MARKO, "/help")
    await world.telegram.say(MARKO, "/terms")
    await world.telegram.say(IRYNA, "/help")
    await world.service.inbox.settle()
    while await world.service.outbox.run_once():
        pass
    assert (len(world.telegram.to(MARKO.id)), len(world.telegram.to(IRYNA.id))) == (1, 1)
    await world.sql("update outbox set sent_at = sent_at - interval '1 second'")
    assert await world.service.outbox.run_once()
    assert len(world.telegram.to(MARKO.id)) == 2


async def test_new_order_survives_a_long_silence_of_telegram(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    assert await world.service.outbox.run_once()
    world.telegram.faults.fail("sendMessage", *("down",) * 12)
    for _ in range(13):
        await world.service.outbox.run_once()
        longest = await world.sql("select max(not_before) - now() from outbox")
        assert longest.total_seconds() <= 300
        await world.skip_waiting()
    assert len(world.about(STAFF_CHAT, "Нове замовлення")) == 1


async def test_nobody_listening_is_not_a_doubt(world: World) -> None:
    """The connection was refused, so the message certainly did not arrive."""
    await world.order(MARKO)
    api = world.service.bot.session.api
    from aiogram.client.telegram import TelegramAPIServer

    world.service.bot.session.api = TelegramAPIServer.from_base("http://127.0.0.1:9")
    assert await world.service.outbox.run_once()
    assert await state(world, "прийнято") == ["waiting"]
    world.service.bot.session.api = api
    await world.skip_waiting()
    await world.settle()
    assert len(world.about(MARKO.id, "прийнято")) == 1


async def test_sender_that_died_half_way_leaves_a_doubt(world: World) -> None:
    await world.order(MARKO)
    await world.sql(
        "update outbox set state = 'sending', attempts = 1, lease_token = gen_random_uuid(),"
        " lease_until = now() - interval '1 second' where audience = 'user'"
    )
    await world.settle()
    assert await state(world, "прийнято") == ["doubtful"]


async def test_message_on_its_way_is_finished_before_the_end(world: World) -> None:
    await world.order(MARKO)
    gate = world.telegram.faults.pause_after("sendMessage")
    sending = asyncio.create_task(world.service.outbox.run_once())
    await gate.reached()
    sending.cancel()
    await asyncio.sleep(0)
    gate.open()
    with pytest.raises(asyncio.CancelledError):
        await sending
    assert await state(world, "прийнято") == ["sent"]


async def test_order_in_the_trash(world: World) -> None:
    await world.bind_staff_chat()
    order = await world.order(MARKO)
    await world.settle()
    await world.shop.set_status(order["id"], "trash")
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "cancelled"
    assert len(world.about(STAFF_CHAT, "видалено в WooCommerce")) == 1
    # Deleted for good later: no news. Taken out of the trash: the order goes on.
    await world.shop.set_status(order["id"], "processing")
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"
    assert await world.sql("select attention is null from orders")


async def test_two_senders_keep_the_order_of_messages(world: World) -> None:
    order = await world.order(MARKO)
    await world.shop.set_status(order["id"], "on-hold")
    await world.service.catalog.refresh_order()
    gate = world.telegram.faults.pause_before("sendMessage")
    first = asyncio.create_task(world.service.outbox.run_once())
    await gate.reached()
    await world.sql("delete from outbox where audience = 'staff'")
    assert not await world.service.outbox.run_once(), "the second message must wait its turn"
    gate.open()
    await first
    await world.settle()
    assert ["прийнято" in m.text for m in world.telegram.to(MARKO.id)] == [True, False]


async def test_buyer_who_closed_the_bot(world: World) -> None:
    world.telegram.closed_to_bot.add(MARKO.id)
    order = await world.order(MARKO)
    await world.settle()
    assert await state(world, "прийнято") == ["failed"]
    assert await world.sql("select can_message from buyers where id = $1", MARKO.id) is False
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"


async def test_names_cannot_inject_markup(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(Person(1003, "<b>Bob</b> & co"))
    await world.settle()
    assert "&lt;b&gt;Bob&lt;/b&gt; &amp; co" in world.about(STAFF_CHAT, "Нове замовлення")[0].text


# ------------------------------------------------------------------ the staff chat


async def test_without_a_staff_chat_orders_go_to_the_owner(world: World) -> None:
    await world.order(MARKO)
    await world.settle()
    assert len(world.about(OWNER.id, "Нове замовлення")) == 1


async def test_staff_chat_changes_while_an_order_is_being_sent(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.service.outbox.run_once()  # the buyer's message
    gate = world.telegram.faults.pause_after("sendMessage")
    sending = asyncio.create_task(world.service.outbox.run_once())
    await gate.reached()
    await world.telegram.say(OWNER, "/bind", chat=-100777)
    await world.service.inbox.settle()
    gate.open()
    await sending
    await world.settle()
    assert world.about(STAFF_CHAT, "Нове замовлення") == [], "removed from the old chat"
    assert len(world.about(-100777, "Нове замовлення")) == 1


async def test_group_becomes_a_supergroup(world: World) -> None:
    await world.bind_staff_chat()
    world.telegram.moved_chats[STAFF_CHAT] = -100900
    await world.order(MARKO)
    await world.settle()
    assert len(world.about(-100900, "Нове замовлення")) == 1
    assert await world.sql("select chat_id from staff_chat") == -100900


async def test_bot_thrown_out_of_the_staff_chat(world: World) -> None:
    await world.bind_staff_chat()
    world.telegram.closed_to_bot.add(STAFF_CHAT)
    await world.order(MARKO)
    await world.settle()
    assert len(world.about(OWNER.id, "Нове замовлення")) == 1


async def test_staff_chat_where_the_bot_may_not_write(world: World) -> None:
    await world.bind_staff_chat()
    world.telegram.muted.add(STAFF_CHAT)
    await world.order(MARKO)
    await world.settle()
    assert len(world.about(OWNER.id, "Нове замовлення")) == 1
    # The owner can answer from their own chat, although another one is bound.
    card = world.about(OWNER.id, "Нове замовлення")[0]
    await world.telegram.say(OWNER, "Чекаємо на вас", reply_to=card)
    await world.settle()
    assert len(world.about(MARKO.id, "Чекаємо на вас")) == 1


async def test_nobody_on_the_staff_side_takes_messages(world: World) -> None:
    """The owner has never opened the bot, and the staff chat is closed. Nothing may be lost."""
    await world.bind_staff_chat()
    world.telegram.closed_to_bot |= {STAFF_CHAT, OWNER.id}
    await world.order(MARKO)
    await world.settle()
    assert await state(world, "Нове замовлення") == ["waiting"]
    world.telegram.closed_to_bot.clear()
    await world.order(IRYNA)
    await world.settle()
    assert len(world.about(OWNER.id, "Нове замовлення")) == 1, "a new one does not wait for it"
    await world.skip_waiting()
    await world.settle()
    assert len(world.about(OWNER.id, "Нове замовлення")) == 2


@pytest.mark.parametrize("person", [MARKO, MANAGER])
async def test_only_the_owner_can_bind_a_chat(world: World, person: Person) -> None:
    await world.sql("insert into staff values ($1, 'Павло', 900)", MANAGER.id)
    await world.telegram.say(person, "/bind", chat=-100666)
    await world.telegram.say(person, "/invite")
    await world.telegram.say(person, "/staff")
    await world.settle()
    assert await world.sql("select count(*) from staff_chat") == 0
    assert await world.sql("select count(*) from staff_invites") == 0


async def test_invitation_works_once(world: World) -> None:
    await world.telegram.say(OWNER, "/invite")
    await world.settle()
    token = world.telegram.to(OWNER.id)[-1].text.rpartition("start=")[2]
    await asyncio.gather(
        world.telegram.say(MANAGER, f"/start {token}"),
        world.telegram.say(Person(666, "Чужий"), f"/start {token}"),
    )
    await world.settle()
    assert await world.sql("select count(*) from staff") == 1


async def test_manager_and_buyer_write_to_each_other(world: World) -> None:
    await world.sql("insert into staff values ($1, 'Павло', 900)", MANAGER.id)
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    card = world.about(STAFF_CHAT, "Нове замовлення")[0]
    await world.telegram.say(MANAGER, "Є лише синя, підійде?", chat=STAFF_CHAT, reply_to=card)
    await world.settle()
    question = world.about(MARKO.id, "підійде?")[0]
    assert "Комора" in question.text
    assert "Павло" not in question.text, "the buyer talks to the shop"

    await world.telegram.say(MARKO, "Так, дякую", reply_to=question)
    await world.settle()
    answer = world.about(STAFF_CHAT, "Так, дякую")[0]
    await world.telegram.say(MANAGER, "Чудово", chat=STAFF_CHAT, reply_to=answer)
    await world.settle()
    assert len(world.about(MARKO.id, "Чудово")) == 1


async def test_reply_from_somebody_who_is_not_a_manager_any_more(world: World) -> None:
    await world.sql("insert into staff values ($1, 'Павло', 900)", MANAGER.id)
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    card = world.about(STAFF_CHAT, "Нове замовлення")[0]
    await world.telegram.press(OWNER, card, data=f"fire:{MANAGER.id}")
    await world.settle()
    await world.telegram.say(MANAGER, "Переказуйте на мою картку", chat=STAFF_CHAT, reply_to=card)
    await world.telegram.press(MANAGER, card)
    await world.settle()
    assert world.about(MARKO.id, "картку") == []
    assert "Ви не менеджер цього магазину." in world.telegram.alerts
    assert await world.sql("select claimed_by from orders") is None


async def test_manager_is_fired_while_a_reply_waits_in_the_queue(world: World) -> None:
    await world.sql("insert into staff values ($1, 'Павло', 900)", MANAGER.id)
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    card = world.about(STAFF_CHAT, "Нове замовлення")[0]
    await world.telegram.say(MANAGER, "Переказуйте на мою картку", chat=STAFF_CHAT, reply_to=card)
    await world.service.inbox.settle()
    assert await state(world, "картку") == ["waiting"]
    await world.telegram.press(OWNER, card, data=f"fire:{MANAGER.id}")
    await world.settle()
    assert world.about(MARKO.id, "картку") == []
    assert await state(world, "картку") == ["skipped"]


async def test_firing_waits_for_a_reply_that_has_already_begun(world: World) -> None:
    await world.sql("insert into staff values ($1, 'Павло', 900)", MANAGER.id)
    pool = world.service.pool
    async with pool.acquire() as writing, pool.acquire() as firing:
        turn = writing.transaction()
        await turn.start()
        await writing.fetchval("select name from staff where user_id = $1 for share", MANAGER.id)
        fire = asyncio.create_task(firing.execute("delete from staff"))
        while not await writing.fetchval(
            "select exists (select 1 from pg_locks where not granted and pid = $1)",
            firing.get_server_pid(),
        ):
            await asyncio.sleep(0.01)
        assert not fire.done()
        await turn.commit()
        await fire


async def test_reply_in_a_chat_that_is_no_longer_the_staff_chat(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    card = world.about(STAFF_CHAT, "Нове замовлення")[0]
    await world.telegram.say(OWNER, "/bind", chat=-100777)
    await world.settle()
    await world.telegram.say(OWNER, "Привіт", chat=STAFF_CHAT, reply_to=card)
    await world.settle()
    assert world.about(MARKO.id, "Привіт") == []


async def test_manager_learns_that_the_buyer_was_not_reached(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    card = world.about(STAFF_CHAT, "Нове замовлення")[0]
    world.telegram.closed_to_bot.add(MARKO.id)
    await world.telegram.say(OWNER, "Вітаю", chat=STAFF_CHAT, reply_to=card)
    await world.settle()
    assert len(world.about(STAFF_CHAT, "не отримав")) == 1


async def test_buyer_cannot_answer_about_somebody_elses_order(world: World) -> None:
    await world.order(MARKO)
    await world.settle()
    message = world.telegram.to(MARKO.id)[0]
    message.chat_id = 1002
    await world.telegram.say(Person(1002, "Ірина"), "Скасуйте!", reply_to=message)
    await world.settle()
    assert world.about(OWNER.id, "Скасуйте!") == []


# ------------------------------------------------------------------ reminders


async def abandoned_cart(world: World) -> None:
    await world.enter(MARKO)
    await world.telegram.say(MARKO, "/start")
    await world.put(MARKO, 12)
    await world.settle()
    await world.sql("update carts set updated_at = now() - interval '2 days'")


async def test_no_reminder_without_consent(world: World) -> None:
    await abandoned_cart(world)
    assert await reminders.remind(world.service.pool, world.service.settings) == 0


async def test_one_reminder_with_consent(world: World) -> None:
    await abandoned_cart(world)
    await world.call(MARKO, "PUT", "/preferences", reminders=True)
    for _ in range(3):
        await reminders.remind(world.service.pool, world.service.settings)
        await world.settle()
    found = world.about(MARKO.id, "ще є товари")
    assert len(found) == 1
    await world.telegram.press(MARKO, found[0])
    await world.settle()
    assert await world.sql("select reminders_since from buyers") is None


@pytest.mark.parametrize("change", ["consent", "cart", "blocked"])
async def test_reminder_is_dropped_if_things_change_in_the_queue(world: World, change: str) -> None:
    await abandoned_cart(world)
    await world.call(MARKO, "PUT", "/preferences", reminders=True)
    assert await reminders.remind(world.service.pool, world.service.settings) == 1
    if change == "consent":
        await world.call(MARKO, "PUT", "/preferences", reminders=False)
    elif change == "cart":
        await world.put(MARKO, 12, 0)
    else:
        await world.sql("update buyers set blocked_at = now()")
    await world.settle()
    assert world.about(MARKO.id, "ще є товари") == []


# ------------------------------------------------------------------ updates


async def test_failed_update_is_tried_again(world: World) -> None:
    order = await world.order(MARKO, payment="card")
    world.telegram.faults.fail("answerPreCheckoutQuery", "500")
    slug = order["invoice_url"].rpartition("/")[2]
    asking = asyncio.create_task(world.telegram.ask_to_pay(MARKO, world.telegram.invoices[slug]))
    while not await world.sql("select exists (select 1 from inbox where attempts = 1)"):
        await asyncio.sleep(0.01)
    await world.service.inbox.settle()
    await world.skip_waiting()
    assert await world.service.inbox.run_once()
    assert (await asking).approved
    assert await world.sql("select count(*) from inbox where payload is not null") == 0


async def test_forget_me(world: World) -> None:
    order = await world.order(MARKO)
    await world.settle()
    await world.telegram.say(MARKO, "/forget")
    await world.settle()
    ask = world.about(MARKO.id, "Видалити ваш кошик")[0]
    await world.telegram.press(MARKO, ask)
    await world.settle()
    assert len(world.about(MARKO.id, "незавершене")) == 1

    await world.shop.set_status(order["id"], "completed")
    await world.settle()
    await world.telegram.press(MARKO, ask)
    await world.settle()
    assert await world.sql("select count(*) from buyers") == 0
    assert (await world.call(MARKO, "GET", "/cart")).status_code == 401
    left = await world.rows("select buyer_id, request from orders")
    assert left == [{"buyer_id": None, "request": None}]


async def test_order_placed_while_the_buyer_is_being_forgotten(world: World) -> None:
    await world.put(MARKO, 12)
    quote = await world.quote(MARKO)
    await world.telegram.say(MARKO, "/forget")
    await world.settle()
    ask = world.about(MARKO.id, "Видалити ваш кошик")[0]
    gate = world.shop.faults.pause_before("place")
    placing = asyncio.create_task(
        world.call(MARKO, "POST", "/orders", quote_id=quote["id"], payment="cod")
    )
    await gate.reached()
    await world.telegram.press(MARKO, ask)
    await world.service.inbox.settle()
    gate.open()
    assert (await placing).json()["stage"] == "processing"
    assert await world.sql("select count(*) from buyers") == 1


async def test_commands_answer_in_the_buyers_language(world: World) -> None:
    john = Person(1004, "John", "en-GB")
    for command in ("/start", "/orders", "/help", "/terms", "/privacy"):
        await world.telegram.say(john, command)
    await world.settle()
    texts = [message.text for message in world.telegram.to(john.id)]
    assert len(texts) == 5
    assert "Welcome to <b>Комора</b>" in texts[0]


async def test_polling_handles_an_update_once(world: World) -> None:
    world.telegram.webhook = ""
    await world.telegram.say(MARKO, "/start")
    world.telegram.faults.fail("getUpdates", "lost")
    polling = asyncio.create_task(world.service.poll())
    try:
        async with asyncio.timeout(20):
            while not world.telegram.to(MARKO.id):
                await world.settle()
                await asyncio.sleep(0.05)
        await world.telegram.say(MARKO, "/start")
        async with asyncio.timeout(20):
            while len(world.telegram.to(MARKO.id)) < 2:
                await world.settle()
                await asyncio.sleep(0.05)
    finally:
        polling.cancel()
    assert await world.sql("select count(*) from inbox") == 2


async def press_forget(world: World) -> None:
    await world.telegram.say(MARKO, "/forget")
    await world.settle()
    await world.telegram.press(MARKO, world.about(MARKO.id, "Видалити ваш кошик")[-1])
    await world.settle()


async def test_forgetting_does_not_open_the_shop_again(world: World) -> None:
    await world.enter(MARKO)
    await world.sql("update buyers set blocked_at = now(), first_name = 'Марко'")
    await press_forget(world)
    rows = await world.rows("select id, first_name, blocked_at is not null as closed from buyers")
    assert rows == [{"id": MARKO.id, "first_name": "", "closed": True}]
    signed = world.telegram.init_data(MARKO)
    assert (await world.http.post("/api/session", json={"init_data": signed})).status_code != 200


async def test_forgetting_leaves_no_name_or_address(world: World) -> None:
    await world.bind_staff_chat()
    order = await world.order(MARKO)
    await world.shop.set_status(order["id"], "failed")  # nobody will finish this one
    await world.settle()
    assert "Марко" in world.about(STAFF_CHAT, "Нове замовлення")[0].text
    await press_forget(world)
    assert await world.sql("select count(*) from buyers") == 0
    async with world.service.pool.acquire() as conn:
        tables = await conn.fetch("select tablename from pg_tables where schemaname = 'public'")
        for (table,) in tables:
            rows = await conn.fetch(f"select t::text as row from {table} t")  # noqa: S608
            assert not [row for row in rows if "Марко" in row["row"] or "Львів" in row["row"]]


async def test_buyer_who_writes_too_much(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    asked = world.about(MARKO.id, "прийнято")[0]
    for number in range(22):
        await world.telegram.say(MARKO, f"Де моє замовлення? {number}", reply_to=asked)
        await world.settle()
    assert len(world.about(STAFF_CHAT, "Де моє")) == 20
    assert len(world.about(MARKO.id, "Забагато повідомлень")) == 2
    await world.sql("update buyers set blocked_at = now()")
    await world.telegram.say(MARKO, "Впустіть", reply_to=asked)
    await world.settle()
    assert world.about(STAFF_CHAT, "Впустіть") == []


async def test_flood_of_commands_does_not_fill_the_queue(world: World) -> None:
    for _ in range(30):
        await world.telegram.say(MARKO, "/help")
        await world.service.inbox.settle()
    assert await world.sql("select count(*) from outbox") == 20


async def test_buyer_who_writes_in_a_hurry_is_read_in_order(world: World) -> None:
    await world.bind_staff_chat()
    await world.order(MARKO)
    await world.settle()
    asked = world.about(MARKO.id, "прийнято")[0]
    for number in range(8):
        await world.telegram.say(MARKO, f"Рядок {number}", reply_to=asked)
    await world.settle()
    seen = [message.text[-1] for message in world.about(STAFF_CHAT, "Рядок")]
    assert "".join(seen) == "01234567"


async def test_payment_is_never_given_up(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mistake in our own code must not eat the only message about the money."""
    order = await world.order(MARKO, payment="card")
    await world.settle()
    orders = world.service.orders
    works = orders.record_payment

    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(orders, "record_payment", broken)
    await world.telegram.pay(MARKO, order["invoice_url"])
    for _ in range(9):
        await world.skip_waiting()
        assert await world.service.inbox.run_once()
    monkeypatch.setattr(orders, "record_payment", works)
    await world.skip_waiting()
    assert await world.service.inbox.run_once()
    await world.settle()
    assert (await world.look(MARKO, order["id"]))["stage"] == "processing"
