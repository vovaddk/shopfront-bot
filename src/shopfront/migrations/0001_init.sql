-- Buyers. The id is the Telegram user id, which is also the id of the private chat with the bot.
create table buyers (
    id              bigint primary key,
    first_name      text not null default '',
    language        text not null default 'uk' check (language in ('uk', 'en')),
    can_message     boolean not null default false,
    reminders_since timestamptz,            -- null: the buyer has not agreed to reminders
    blocked_at      timestamptz,            -- set by the shop, closes the Mini App
    created_at      timestamptz not null default now()
);

create table sessions (
    token_hash bytea primary key,
    buyer_id   bigint not null references buyers on delete cascade,
    expires_at timestamptz not null
);
create index sessions_buyer on sessions (buyer_id);

-- The copy of the catalogue. The shop is the only source of truth; these rows are for browsing.
create table categories (
    id        bigint primary key,
    parent_id bigint not null default 0,
    name      text not null,
    position  integer not null default 0
);

create table products (
    id           bigint primary key,
    name         text not null,
    summary      text not null default '',
    description  text not null default '',
    images       jsonb not null default '[]',
    attributes   jsonb not null default '[]',
    category_ids bigint[] not null default '{}',
    position     bigint not null default 0,
    search       text not null default '',
    scan         bigint not null default 0,
    synced_at    timestamptz not null default now()
);
create index products_categories on products using gin (category_ids);

-- What can really be put into a cart: a simple product, or one variation of a variable one.
create table offers (
    id            bigint primary key,
    product_id    bigint not null references products on delete cascade,
    options       jsonb not null default '{}',
    label         text not null default '',
    price_minor   bigint not null check (price_minor >= 0),
    regular_minor bigint not null check (regular_minor >= 0),
    in_stock      boolean not null,
    stock_left    bigint,                   -- null: the shop does not count this one
    image         text,
    position      integer not null default 0
);
create index offers_product on offers (product_id);

-- Things to read again from the shop. A webhook only adds a row here.
-- `generation` grows when a new hint arrives while the previous one is being handled.
create table refresh (
    kind       text not null check (kind in ('product', 'order')),
    ref        text not null,
    generation bigint not null default 1,
    attempts   integer not null default 0,
    not_before timestamptz not null default now(),
    primary key (kind, ref)
);

create table settings (
    key   text primary key,
    value jsonb not null
);

create table carts (
    buyer_id         bigint primary key references buyers on delete cascade,
    version          bigint not null default 1,
    updated_at       timestamptz not null default now(),
    reminded_version bigint
);

create table cart_items (
    buyer_id   bigint not null references carts on delete cascade,
    offer_id   bigint not null,
    quantity   integer not null check (quantity between 1 and 99),
    name       text not null,
    seen_minor bigint not null,             -- the price the buyer saw; never used to charge
    added_at   timestamptz not null default now(),
    primary key (buyer_id, offer_id)
);

-- Prices the shop confirmed a moment ago, with the delivery details they were computed for.
create table quotes (
    id           uuid primary key,
    buyer_id     bigint not null references buyers on delete cascade,
    cart_version bigint not null,
    contact      jsonb not null,
    shipping_id  text not null,
    lines        jsonb not null,
    shipping     jsonb not null,
    total_minor  bigint not null check (total_minor > 0),
    currency     text not null,
    expires_at   timestamptz not null
);
create index quotes_expiry on quotes (expires_at);

create table staff (
    user_id    bigint primary key,
    name       text not null default '',
    added_by   bigint not null,
    created_at timestamptz not null default now()
);

create table staff_invites (
    token_hash bytea primary key,
    created_by bigint not null,
    expires_at timestamptz not null
);

-- At most one chat receives new orders.
create table staff_chat (
    only_row boolean primary key default true check (only_row),
    chat_id  bigint not null,
    title    text not null default '',
    bound_by bigint not null
);

create table orders (
    id             uuid primary key,        -- also the idempotency key in the shop
    quote_id       uuid not null unique,    -- one confirmation screen, one order
    buyer_id       bigint references buyers on delete set null,
    language       text not null,
    payment        text not null check (payment in ('card', 'cod')),
    state          text not null default 'placing' check (state in ('placing', 'rejected', 'placed')),
    rejection      jsonb,
    request        jsonb,                   -- personal data; erased as soon as the shop has the order
    lines          jsonb not null,
    shipping       jsonb not null,
    total_minor    bigint not null check (total_minor > 0),
    currency       text not null,
    number         text,
    shop_order_id  bigint unique,
    shop_status    text,
    shop_revision  bigint not null default 0,
    cancel_reason  text check (cancel_reason in ('buyer', 'expired', 'unpayable')),
    pay_until      timestamptz,
    invoice_url    text,
    checkout_query text,                    -- the payment that is being confirmed right now
    checkout_at    timestamptz,
    checkout_yes   boolean not null default false,  -- we have already told Telegram to go on
    paid_at        timestamptz,
    attention      text,                    -- why a person has to look at this order
    claimed_by     bigint,
    work_token     uuid,
    work_until     timestamptz,
    work_after     timestamptz not null default now(),
    work_attempts  integer not null default 0,
    created_at     timestamptz not null default now(),
    check (state <> 'placed' or (shop_order_id is not null and shop_status is not null and number is not null))
);
create index orders_buyer on orders (buyer_id, created_at desc);
create index orders_open on orders (work_after) where state <> 'rejected';
-- A buyer cannot start a second order while the shop has not answered about the first.
create unique index orders_one_placing on orders (buyer_id) where state = 'placing';

-- Money that Telegram says has moved. Rows are only added.
create table payments (
    id                 bigint generated always as identity primary key,
    telegram_charge_id text not null unique,
    provider_charge_id text not null,
    order_id           uuid references orders,
    payer_id           bigint not null,
    amount_minor       bigint not null,
    currency           text not null,
    verdict            text not null check (verdict in ('accepted', 'duplicate', 'late', 'mismatch', 'unknown_order')),
    recorded_in_shop   timestamptz,
    received_at        timestamptz not null default now()
);
create unique index payments_one_accepted on payments (order_id) where verdict = 'accepted';

-- Updates from Telegram, stored before they are handled. The payload is erased afterwards.
create table inbox (
    update_id   bigint primary key,
    payload     jsonb,
    attempts    integer not null default 0,
    lease_until timestamptz,
    done_at     timestamptz,
    failed      boolean not null default false,
    received_at timestamptz not null default now()
);
create index inbox_waiting on inbox (update_id) where done_at is null;

-- Every message the bot sends. The unique key makes "say this once" a rule of the database.
create table outbox (
    id          bigint generated always as identity primary key,
    dedupe_key  text not null unique,
    audience    text not null check (audience in ('user', 'staff')),
    user_id     bigint,                     -- null for staff: the chat is looked up when sending
    order_id    uuid references orders on delete cascade,
    payload     jsonb not null,
    guard       jsonb,                      -- a condition that must still hold when sending
    on_doubt    text not null default 'stop' check (on_doubt in ('stop', 'repeat')),
    state       text not null default 'waiting'
                check (state in ('waiting', 'sending', 'sent', 'doubtful', 'failed', 'skipped')),
    attempts    integer not null default 0,
    not_before  timestamptz not null default now(),
    refused     bigint[] not null default '{}',  -- chats that would not take a message for the staff
    parked      boolean not null default false,  -- nobody takes it: others may go first
    sent_at     timestamptz,
    lease_until timestamptz,
    lease_token uuid,
    chat_id     bigint,
    message_id  bigint,
    error       text,
    created_at  timestamptz not null default now(),
    check ((audience = 'user') = (user_id is not null))
);
create index outbox_waiting on outbox (id) where state in ('waiting', 'sending');
create index outbox_sent on outbox (sent_at) where sent_at is not null;

-- Which order a message in the staff chat is about, so that a reply finds the buyer.
create table staff_messages (
    chat_id    bigint not null,
    message_id bigint not null,
    order_id   uuid not null references orders on delete cascade,
    primary key (chat_id, message_id)
);

create table journal (
    id       bigint generated always as identity primary key,
    at       timestamptz not null default now(),
    actor    bigint not null,
    action   text not null,
    order_id uuid,
    details  jsonb not null default '{}'
);
