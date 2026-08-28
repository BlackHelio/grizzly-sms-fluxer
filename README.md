# Grizzly SMS Fluxer Bot 🐻

A **Fluxer** bot (built on [`fluxer-py`](https://pypi.org/project/fluxer-py/),
the function/decorator-based successor to `discord.py`) that talks to the
**[Grizzly SMS](https://grizzlysms.com)** API: request virtual phone numbers,
check activation status, query balance, list services/countries/prices, and
top up via crypto.

The PyPI package name is ``fluxer-py`` but the *import* name is ``fluxer``::

    import fluxer
    from fluxer import Bot, Intents

This mirrors the reference Grizzly SMS stock bot
(https://github.com/ErwannCharlier/GrizzlySmsBot) which polls the same endpoint,
but swaps the ntfy webhook for a live Fluxer front-end and implements the whole
Grizzly SMS activation API instead of just ``getNumber``.

API workflow
------------
1. Connect to the Fluxer gateway via `fluxer.Bot` (async).
2. Register `!grizzly` style commands on a text channel.
3. `!grizzly <service> [<max_price>]` opens a number request. The bot first
   asks Grizzly for all prices (`getPrices`) and picks the **cheapest** country
   that serves the service and is within the price cap (`max_price`), so you
   never overpay. If prices are unavailable it falls back to
   `grizzly_default_country`.
4. The bot opens the number (`getNumber`), then hands it to a **background
   SMS monitor** thread. The monitor polls `getStatusV2` until Grizzly returns a
   code/SMS, posts the code (and SMS body) back to the channel, and — if nothing
   arrives within `sms_timeout_seconds` (default 300s) — **auto-cancels** the
   activation (`setStatus -1`) so the balance is not wasted.
5. Each running request is handled by its own monitor thread, so the bot runs
   `THREADS` requests in parallel. When a request finishes (code received,
   auto-cancelled, or the price cap elapsed) the bot posts back to the channel —
   even if the original caller is gone — by channel id.
6. After a request finishes the bot posts the account balance. If the balance
   is too low to cover the price, it tells the user to top up (via
   `!grizzly topup`).
7. Extra commands: `status`/`status2`, `setstatus`, `balance`, `services`,
   `countries`, `prices`, `topup`, `auth`, `admin`, `stop`.

Auth
----
By default the bot accepts requests from **everyone** in the channel. To lock it
down, put allowed account ids in `authenticated_account_ids` (a JSON list) in
`config.json` — then only those ids may request numbers. An admin may add or
remove allowed users at runtime with `!grizzly auth add/remove/list`.

An admin is any account id listed in `admin_account_ids` (JSON list) in
`config.json`. Admin-only commands are `!grizzly auth ...`, `!grizzly admin ...`,
`!grizzly status`, `!grizzly status2`, and `!grizzly setstatus`.

Thread pool
-----------
Acquisition is a blocking HTTP loop. Rather than block the event loop, each
``acquire()`` runs the loop on a :class:`asyncio.to_thread` worker, and the
bot caps the number of concurrent acquisitions at ``THREADS`` using an
:class:`asyncio.Semaphore`. This is how the bot "runs multiple threads
depending on how many phone numbers you currently have active" -- every
``!grizzly <service>`` call takes a slot; idle slots are free, so you can
concurrently fetch as many numbers as your thread limit allows. When a slot
becomes free (request done or cancelled) a new one may start immediately.

> **Semaphore safety:** acquisition originally leaked the slot if the
> `ctx.send` post or a pre-request confirmation raised (a transient gateway
> hiccup, rate limit, or closed connection). Two leaks exhausted the worker
> pool and every future request blocked forever on `acquire()` — surfacing as
> "the message was deleted but the bot never responded." Acquisition is now
> wrapped so the slot is always released. Don't rely on the semaphore alone as
> a back-pressure limiter — it caps concurrency, it does not stop a flood of
> requests from queuing.

## Commands

Default prefix is `!grizzly`. Run `!grizzly help` in the channel for a live copy.

|| Command | Description |
|| --- | --- |
|| `!grizzly wx` | Request a number for service `wx` — cheapest country within your cap |
|| `!grizzly wx 2.0` | …with a price cap of 2.0 (skips anything pricier) |
|| `!grizzly wx 2.0 3` | …with a cap of 2.0 on page 3 of the services listing (free-form, page if the last token is a number) |
|| `!g` | alias for `!grizzly` (same subcommands) |
|| `!grizzly status 583924716` | (admin) Fetch activation status (`STATUS_OK:<code>`) |
|| `!grizzly status2 583924716` | (admin) Fetch full SMS + code (JSON v2) |
|| `!grizzly setstatus 583924716 3` | (admin) Set activation status: `-1`/`8` cancel, `1` ready, `3` wait-code, `6` complete |
| `!grizzly balance` | Show account balance |
|| `!grizzly services` | List available services |
|| `!grizzly services <page>` | List services on a page (e.g. `21`) |
|| `!grizzly services <letter>` | List services starting with a letter (any case, e.g. `E`/`e`) |
|| `!grizzly countries` | List supported countries |
|| `!grizzly countries <page>` | List countries on a page (e.g. `21`) |
|| `!grizzly countries <letter>` | List countries whose code/name starts with a letter (any case) |
| `!grizzly prices wx 62` | Show prices (optionally filtered by service/country) |
| `!grizzly auth list` | (admin) List allowed account ids |
| `!grizzly auth add <id>` | (admin) Allow a user to use the bot |
| `!grizzly auth remove <id>` | (admin) Remove a user from the allowlist |
| `!grizzly admin list` | (admin) List admin ids |
| `!grizzly admin add <id>` | (admin) Grant admin |
| `!grizzly topup` | Show the top-up address (see below) |
| `!grizzly help` | Show help |
| `!grizzly stop` | Stop the bot (cancels active requests) |

## Crypto top-up

Grizzly's `GetStaticCryptoWallet` endpoint returns a **USDT (Tron)** wallet
address. `!grizzly topup` shows it; the same address is shown automatically when
the balance is too low for a request. Funds are credited automatically for
amounts starting from 50 USD.

## Grizzly SMS API

| | |
| --- | --- |
| Endpoint | `https://api.grizzlysms.com/stubs/handler_api.php` (GET) |
| Required params | `api_key`, `action`, `service`, `country`, `maxPrice` |
| Number success | `ACCESS_NUMBER:<activation_id>:<phone_number>`; otherwise `NO_NUMBERS` |
| Countries shape | `getCountries` → `{ "<code>": { "id", "eng" }, … }` (a dict, not an array) |
| Docs | <https://grizzlysms.com/docs> (also <https://grizzlysms.com/docs-old>) |
| Top-up (crypto wallet) | `https://api.grizzlysms.com/public/crypto/wallet?api_key=$api_key&coin=usdt&network=tron` (GET) → `{ "wallet_address": "…" }`. `coin`/`network` optional (defaults USDT/Tron). |

## Deploying (Docker)

Deploy with plain `docker compose` — the file `docker-compose.yml` in this repo
builds the image locally from the `Dockerfile`. Nothing is fetched from a
registry.

```bash
# 1. Get the code
git clone https://github.com/BlackHelio/grizzly-sms-fluxer.git
cd grizzly-sms-fluxer

# 2. Fill in the three real values in config.json (placeholder values committed)
$EDITOR config.json

# 3. Build + start (detach)
docker compose up -d --build

# 4. Watch logs, stop, update
docker compose logs -f grizzly-bot
docker compose down
# next update: git pull && docker compose up -d --build
```

`config.json` is mounted into the container (see the `volumes:` block in
`docker-compose.yml`) so credentials are never baked into the image. Change the
paths in `docker-compose.yml` if your repo lives somewhere other than
`/srv/grizzly-sms-fluxer`.

## Configuration

Only **three** keys are needed to run the bot — the rest have sensible
built-in defaults in the code, so you can leave them entirely alone. The
`config.json` file lives in the repo, mounted into the container by
`docker-compose.yml`.

```json
{
    "grizzly_api_key": "REPLACE_WITH_YOUR_GRIZZLY_API_KEY",
    "fluxer_token": "REPLACE_WITH_YOUR_FLUXER_BOT_TOKEN",
    "fluxer_channel_id": "REPLACE_WITH_YOUR_FLUXER_CHANNEL_ID"
}
```

A minimal file only needs the three required keys; anything you omit falls back
to the default. Edit in place — the placeholder values are committed, so fill
in real secrets before deploying.

|| Key | Required | Default | Description |
| --- | --- | --- | --- |
| `grizzly_api_key` | yes | — | Grizzly SMS API key |
| `fluxer_token` | yes | — | Fluxer bot token |
| `fluxer_channel_id` | yes | — | Fluxer text channel for commands + results |
| `grizzly_prefix` | no | `!grizzly` | Command prefix (prefix + name) |
| `grizzly_api_url` | no | Grizzly default | Override the Grizzly API endpoint |
| `grizzly_crypto_wallet_url` | no | Grizzly default | Override the crypto wallet endpoint |
| `grizzly_default_country` | no | none | Default country code |
| `grizzly_max_price` | no | `999` | Default price cap |
| `threads` | no | `2` | Background pollers (concurrent requests) |
| `poll_interval` | no | `1.0` | Seconds between Grizzly polls |
| `request_timeout_seconds` | no | `10` | HTTP timeout |
|| `max_request_interval` | no | `5` | Max pause after an HTTP error |
|| `log_level` | no | `INFO` | `INFO` or `DEBUG` |
|| `sms_timeout_seconds` | no | `300` | Seconds to wait for a code before auto-cancelling an activation |
|| `message_ttl_seconds` | no | `30` | Seconds after a bot message is sent before it is auto-deleted; `0` disables |
|| `admin_account_ids` | no | `[]` | JSON list of Fluxer user ids granted admin commands (`auth`, `admin`, `status`, `setstatus`) |
|| `authenticated_account_ids` | no | `[]` | JSON list of Fluxer user ids allowed to request numbers; empty = everyone |
|| `confirmation_required` | no | `false` | Post a ✅/❌ confirmation before requesting a number. **Caveat:** on timeout/absence the confirmation currently resolves as "approved" (the request proceeds) — set `confirmation_required: false` if that's not desired. |

> You only need to fill in the first three. The others are listed here for
> reference; leave them at their defaults unless you have a reason to override.

## Message cleanup

Fluxer bots leave their messages behind unless you delete them, so this bot
cleans up the channel automatically on **two** schedules:

- **Per-message 30s TTL.** Every bot-posted message is scheduled for deletion
  ~30s after it is sent (configurable via `message_ttl_seconds`; `0` disables).
  This covers ephemeral replies, confirm prompts, listings, and any message
  that lingers without being cleared by a command. (The live "requesting a
  number" watch is excluded from this while it's being edited in place — see
  below — then gets one once the request finishes.)
- **On the next command.** On **every command** (`!grizzly …` / `!g …`) the bot
  also purges immediately:
  - the **stale bot responses** from any previous request (ephemeral replies,
    listings, and a previous request's finished watch),
  - any **live watch** from a superseded request, so only one watch is on
    screen at a time (otherwise the old and new ones would both stay),
  - and the **command message you just typed**.

The **incoming Grizzly number / SMS responses are deliberately *not* purged on
a new command** — they are still in use by whatever request is running, and a
fresh `!grizzly` from another user must not wipe them. They are removed later,
either by the per-message `message_ttl_seconds` timer or when you run
`!grizzly stop`.

> The live watch message is posted through a TTL-free send so it isn't deleted
> while it's being edited every 5s. The moment the request finishes, the bot
> hands the finished result to the normal 30s TTL so it self-deletes — and a
> later command purges it too, whichever comes first.

To disable the automatic TTL entirely, set `message_ttl_seconds: 0`.

## Notes

- The **PyPI package** is `fluxer-py`; the **import** name is `fluxer`
  (`import fluxer`, `from fluxer import Bot, Intents`).
- fluxer uses prefix-command matching: `command_prefix="!"` + command name
  `grizzly` matches `!grizzly`. The prefix is configurable via `grizzly_prefix`.
- Rate-limit responsibly; Grizzly may reject over-aggressive polling.
- Fill in real secrets in `config.json` before deploying (placeholder values are committed).

## License

MIT
