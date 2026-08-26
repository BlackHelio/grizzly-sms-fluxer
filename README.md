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
1. Connect to the Fluxer gateway via ``fluxer.Bot`` (async).
2. Register ``!grizzly`` style commands on a text channel.
3. ``!grizzly <service> [<country>] [<max_price>``] opens a number request and
   polls ``getNumber`` until Grizzly returns a real phone number.
4. Each running request is handled by its own background thread, so the bot can
   run ``THREADS`` requests in parallel. When a request finishes (number
   acquired, or the price cap elapses) the bot posts back to the channel — even
   if the original caller is gone -- using ``fluxer.Client.send_message``.
5. After a successful purchase the bot always posts the account balance.
6. If the balance is too low to cover the requested price cap, the bot waits
   for the user to top up (via ``!grizzly topup``) and retries automatically.
7. Extra commands: ``status``/``status2``, ``setstatus``, ``balance``,
   ``services``, ``countries``, ``prices``, ``topup``, ``stop``.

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

## Commands

Default prefix is `!grizzly`. Run `!grizzly help` in the channel for a live copy.

|| Command | Description |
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
| `max_request_interval` | no | `5` | Max pause after an HTTP error |
| `log_level` | no | `INFO` | `INFO` or `DEBUG` |

> You only need to fill in the first three. The others are listed here for
> reference; leave them at their defaults unless you have a reason to override.

## Notes

- The **PyPI package** is `fluxer-py`; the **import** name is `fluxer`
  (`import fluxer`, `from fluxer import Bot, Intents`).
- fluxer uses prefix-command matching: `command_prefix="!"` + command name
  `grizzly` matches `!grizzly`. The prefix is configurable via `grizzly_prefix`.
- Rate-limit responsibly; Grizzly may reject over-aggressive polling.
- Fill in real secrets in `config.json` before deploying (placeholder values are committed).

## License

MIT
