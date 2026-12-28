# Tests

```sh
uv sync
uv run ruff check && uv run ruff format --check
uv run mypy src tests scripts standins
```

## Without a shop

They need PostgreSQL where they may create a database.

```sh
export SHOPFRONT_TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres
uv run pytest -m "not woocommerce"
```

Telegram and the shop are stand-ins with a real HTTP port. A test tells them to lose the next answer, to break the
connection or to say 429, and can stop them in the middle of a request: change something there, then let them go on.

## With a real WooCommerce

They need PHP 8.1 or newer and a MySQL or MariaDB server. No Docker. The first run downloads WordPress and WooCommerce
into `.cache`.

```sh
export TEST_MYSQL=127.0.0.1:3306 TEST_MYSQL_USER=root TEST_MYSQL_PASSWORD=root
uv run pytest -m woocommerce
```

| Variable | |
| --- | --- |
| `TEST_WP`, `TEST_WC` | versions, `7.2` and `11.4.1` by default |
| `TEST_ORDER_STORAGE` | `tables` (default) or `posts`, the older way WooCommerce keeps orders |

The shop runs in two PHP processes, so two buyers can really be at the checkout at the same moment. A small file next to WordPress
(`tests/wordpress/testing.php`) can pause PHP at any hook, kill it there, undo the transaction, break the
connection to the database, or make saving fail.

`tests/test_contract.py` runs the same questions against the stand-in shop and against the real one. This is what keeps the
stand-in honest.

**Without PostgreSQL, PHP or MySQL these tests fail. They are never skipped.**

## The plugin

```sh
cd wordpress
composer install
composer lint
composer analyse
```

## The Mini App

```sh
cd miniapp
npm ci
npm run lint && npm test && npm run build
npx playwright install chromium webkit
npm run e2e          # starts scripts/demo.py by itself, needs PostgreSQL
npm run pictures     # makes the pictures for the README again
```
