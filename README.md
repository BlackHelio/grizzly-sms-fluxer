# Grizzly SMS Fluxer Bot 🐻

A **Fluxer** bot (built on [`fluxer-py`](https://pypi.org/project/fluxer-py/) —
the function/decorator-based successor to `discord.py`) that polls the
**[Grizzly SMS](https://grizzlysms.com)** API for virtual phone numbers and
delivers them into a Fluxer channel in near-real-time.

## What it does

On `!grizzly wx 62 2.0` it opens a Grizzly SMS *number request* and polls
`getNumber` until Grizzly returns a real number (`ACCESS_NUMBER:<id>:<number>`).
Once returned it posts back to your channel with the activation id and the
phone number, e.g.:

```
✅ Number acquired — ACT-999  Phone: +628****6789
```

In practice you type a service (Apple, Google, WhatsApp, Telegram…), optionally
a country code and a price cap, and the bot quietly fetches a disposable number
and reports it back the moment Grizzly has one.

## How it works

1. Connects to the Fluxer gateway via `fluxer.Bot` and listens for `!grizzly`
   commands in a configured text channel.
2. Each request runs on a **background thread** from a pool of `THREADS` slots,
   so the bot can fetch several numbers at once (one slot per active request).
3. On success the bot **posts the number back to the channel** — even after the
   person who issued the command has moved on.
4. After **every purchase** the bot always posts the current account balance.
5. If the balance is too low to cover the price cap, the bot replies with a
   `!grizzly topup` address and returns control — **no automatic retry**; just
   top up and re-run `!grizzly wx`.

This mirrors the reference
[Grizzly SMS stock bot](https://github.com/ErwannCharlier/GrizzlySmsBot),
which polls the same endpoint, but swaps the ntfy webhook for a live Fluxer
front-end and implements the whole Grizzly SMS activation API instead of just
`getNumber`.

## Commands

Default prefix is `!grizzly`. Run `!grizzly help` in the channel for a live copy.

| Command | Description |
| --- | --- |
| `!grizzly wx` | Request a number for service `wx` (Apple) |
| `!grizzly wx 62` | …for country code 62 |
| `!grizzly wx 62 2.0` | …with a price cap of 2.0 (skips anything pricier) |
| `!grizzly status 583924716` | Fetch activation status (`STATUS_OK:<code>`) |
| `!grizzly status2 583924716` | Fetch full SMS + code (JSON v2) |
| `!grizzly setstatus 583924716 3` | Set activation status: `-1`/`8` cancel, `1` ready, `3` wait-code, `6` complete |
| `!grizzly balance` | Show account balance |
| `!grizzly services` | List available services |
| `!grizzly countries` | List supported countries |
| `!grizzly prices wx 62` | Show prices (optionally filtered by service/country) |
| `!grizzly topup` | Show the top-up address (see below) |
| `!grizzly help` | Show help |
| `!grizzly stop` | Stop the bot (cancels active requests) |

## Crypto top-up

Grizzly's `GetStaticCryptoWallet` endpoint returns a **USDT (Tron)** wallet
address. `!grizzly topup` shows it; the same address is shown automatically when
the balance is too low for a request. Funds are credited automatically for
amounts starting from 50 USD.

## Grizzly SMS API

- Endpoint: `https://api.grizzlysms.com/stubs/handler_api.php` (GET)
- Required params: `api_key`, `action`, `service`, `country`, `maxPrice`
- Success: `ACCESS_NUMBER:<activation_id>:<phone_number>`; otherwise `NO_NUMBERS`
- Docs: <https://grizzlysms.com/docs> (also <https://grizzlysms.com/docs-old>)
- Top-up (crypto wallet): `https://api.grizzlysms.com/public/crypto/wallet?api_key=$api_key&coin=usdt&network=tron`
  (GET) → `{"wallet_address": "..."`. `coin`/`network` optional (defaults USDT/Tron).

## Quick start (Docker) ⚡

The fastest way to run this is Compose — build the image, drop in a `.env`, and
go:

```bash
# 1. Create your env from the documented variables below
nano .env            # fill in the three values below

# 2. Build + start (detach)
docker compose up -d --build

# 3. Watch logs, stop, update
docker compose logs -f grizzly-bot
docker compose down
# (next update: git pull && docker compose up -d --build)
```

That's it — the bot runs as `grizzly-bot` and reads credentials from `.env`.

## Deploying in Portainer 🐳

Portainer stacks run this bot with two Portainer-only settings — nothing needs
to change in `docker-compose.yml`:

**1. Environment variables (secrets)** — in the stack editor, add three rows under
the **Environment variables** section. They are injected at deploy time, never
written to disk:

| Name | Value |
| --- | --- |
| `GRIZZLY_API_KEY` | your Grizzly API key |
| `FLUXER_TOKEN` | your Fluxer bot token |
| `FLUXER_CHANNEL_ID` | the text channel for commands + results |

(Optionally `GRIZZLY_PREFIX` and `LOG_LEVEL`.)

**2. Where files go** — Portainer stores the stack under a **Stack base folder**.
Pick it at the top of the stack creation form, e.g.

```
/opt/portainer/stacks/grizzly-sms-fluxer
```

That folder gets the generated compose file and any stack metadata. The bot
writes nothing else at runtime — all output goes to stdout, so there is no data
directory to manage inside the container.

> The Compose file uses standard `docker build` syntax, so it works both as a
> Portainer stack and with plain `docker compose up -d --build`.

## Quick start (bare)

Prefer to run it on your host? Same env, one more step:

```bash
uv venv
uv pip install -r requirements.txt
set -a; source .env; set +a
python bot.py
```

## Configuration

Create a `.env` file in this directory and fill in the values below.

| Variable | Required | Description |
| --- | --- | --- |
| `GRIZZLY_API_KEY` | yes | Grizzly SMS API key |
| `FLUXER_TOKEN` | yes | Fluxer bot token |
| `FLUXER_CHANNEL_ID` | yes | Fluxer text channel for commands + results |
| `GRIZZLY_PREFIX` | no | Command prefix (default `!grizzly`) |
| `GRIZZLY_DEFAULT_COUNTRY` | no | Default country code |
| `GRIZZLY_MAX_PRICE` | no | Default price cap |
| `THREADS` | no | Background pollers (default 2) |
| `POLL_INTERVAL` | no | Seconds between Grizzly polls (default 1.0) |
| `REQUEST_TIMEOUT_SECONDS` | no | HTTP timeout (default 10) |
| `MAX_REQUEST_INTERVAL` | no | Max pause on HTTP error (default 5) |
| `LOG_LEVEL` | no | `INFO` or `DEBUG` |

## Notes

- The **PyPI package** is `fluxer-py`; the **import** name is `fluxer`
  (`import fluxer`, `from fluxer import Bot, Intents`).
- fluxer uses prefix-command matching: `command_prefix="!"` + command name
  `grizzly` matches `!grizzly`. The prefix is configurable via `GRIZZLY_PREFIX`.
- Rate-limit responsibly; Grizzly may reject over-aggressive polling.
- Keep credentials out of git (`.gitignore` covers `.env`).

## License

MIT
