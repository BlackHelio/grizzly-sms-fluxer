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

- Endpoint: `https://api.grizzlysms.com/stubs/handler_api.php` (GET)
- Required params: `api_key`, `action`, `service`, `country`, `maxPrice`
- Success: `ACCESS_NUMBER:<activation_id>:<phone_number>`; otherwise `NO_NUMBERS`
- Docs: <https://grizzlysms.com/docs> (also <https://grizzlysms.com/docs-old>)
- Top-up (crypto wallet): `https://api.grizzlysms.com/public/crypto/wallet?api_key=$api_key&coin=usdt&network=tron`
  (GET) → `{"wallet_address": "..."`. `coin`/`network` optional (defaults USDT/Tron).

## Quick start (Docker) ⚡

Clone the repo, create `config.json`, and go. Everything the bot needs is built
locally from these files — nothing is fetched from a registry.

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

That's it — the bot runs as `grizzly-bot`, with all of its config coming from
`config.json`, which `docker-compose.yml` mounts into the container.

## The Compose File 📋

The real, up-to-date compose file lives in the repo at `docker-compose.yml` —
you don't need to create it manually; the Quick start uses it. It's shown here
for reference so you can see what gets built.

The two bits worth a look are the **`volumes:`** lines — one mounts the folder
holding this repo in, the other mounts `config.json` in — and both paths are
yours to change (see `Volumes` below):

```yaml
services:
  grizzly-bot:
    # Built locally from Dockerfile + bot.py + requirements.txt (no registry pull).
    build:
      context: /srv/grizzly-sms-fluxer
      dockerfile: Dockerfile

    image: grizzly-sms-fluxer:latest
    container_name: grizzly-sms-fluxer
    restart: unless-stopped

    ports:
      - "9098:9098"

    # Absolute host paths.
    volumes:
      - /srv/grizzly-sms-fluxer:/repo:ro
      - /srv/grizzly-sms-fluxer/config.json:/app/config.json:ro
```

> Change the paths after `/srv/grizzly-sms-fluxer/...` if your repo lives elsewhere.

## Config file (JSON) 📋

The bot reads **all** of its config from a JSON file — `config.json` mounted
from the repo (see the `volumes:` above). `config.json`
is committed with placeholder values — edit it in place, fill in the
**three required** values, and leave the rest as they are: every other key has a
sensible built-in default (see `Configuration` below), so you never need to
touch them.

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

## Where the image comes from

`docker-compose.yml` builds the image **locally from the Dockerfile** (`build:`)
— it does **not** pull anything from Docker Hub, GitHub Packages, or any other
registry. The three things Docker needs are:

1. The `Dockerfile`
2. `bot.py` and `requirements.txt` (sent as the build context)
3. The `docker-compose.yml` itself

…and they're all in this repo.

**When you host this on GitHub in the future:** same behavior — Docker still
builds locally. The Dockerfile isn't shipped to a registry, so GitHub (or
Docker Hub) never needs to host the image for you. The only change is the clone
URL (for the quick start):

```bash
git clone https://github.com/BlackHelio/grizzly-sms-fluxer.git
cd grizzly-sms-fluxer
docker compose up -d --build
```

(The compose file is identical either way — `build:` always builds from
what's checked out.)

## Quick start (bare)

Prefer to run it on your host? Edit the committed `config.json` in place, fill
in the three values, and go.

```bash
$EDITOR config.json
python bot.py
```

## Configuration

Only **three** keys are needed to run the bot — the rest have sensible
built-in defaults in the code, so you can leave them entirely alone. The
`config.json` file lives in the repo, mounted into the container by
`docker-compose.yml`.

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

## Volumes

Two bind mounts in the compose — both use **absolute host paths**:

```yaml
volumes:
  - /srv/grizzly-sms-fluxer:/repo:ro
  - /srv/grizzly-sms-fluxer/config.json:/app/config.json:ro
```

The paths on the left are yours to change — point them at wherever your repo
folder and `config.json` actually live, e.g.:

```yaml
volumes:
  - /srv/grizzly/grizzly-sms-fluxer:/repo:ro
  - /srv/grizzly/grizzly-sms-fluxer/config.json:/app/config.json:ro
```

That's the only volume — the bot is stateless, so there's nothing else to
mount.

## Notes

- The **PyPI package** is `fluxer-py`; the **import** name is `fluxer`
  (`import fluxer`, `from fluxer import Bot, Intents`).
- fluxer uses prefix-command matching: `command_prefix="!"` + command name
  `grizzly` matches `!grizzly`. The prefix is configurable via `grizzly_prefix`.
- Rate-limit responsibly; Grizzly may reject over-aggressive polling.
- Fill in real secrets in `config.json` before deploying (placeholder values are committed).

## License

MIT
