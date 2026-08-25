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
you don't need to create it manually; the Quick start and Portainer deploy both
use it. It's shown here for reference so you can see what gets built.

The two bits worth a look before you use it are the **`volumes:`** lines — one
mounts the folder holding this repo in, the other mounts `config.json` in — and
both paths are yours to change (see `Volumes` below). Copy/paste this block if
you're deploying through Portainer, since that's the only place you need to
reproduce the file:

```yaml
services:
  grizzly-bot:
    # Built locally from Dockerfile + bot.py + requirements.txt (no registry pull).
    # build.context points at the repo root so Portainer can find the Dockerfile.
    build:
      context: /srv/grizzly-sms-fluxer
      dockerfile: Dockerfile

    image: grizzly-sms-fluxer:latest
    container_name: grizzly-sms-fluxer
    restart: unless-stopped

    ports:
      - "9098:9098"

    # Absolute host paths (Portainer inline editor can't use "./" relative paths).
    volumes:
      - /srv/grizzly-sms-fluxer:/repo:ro
      - /srv/grizzly-sms-fluxer/config.json:/app/config.json:ro
```

> Change the paths after `/srv/grizzly-sms-fluxer/...` if your repo lives elsewhere. The
> `build.context` is the crucial fix for the classic Portainer error
> *"failed to read dockerfile: open Dockerfile: no such file or directory"* —
> without it, Portainer builds from its own empty stack folder.

## Config file (JSON) 📋

The bot reads **all** of its config from a JSON file. In Docker/Portainer that's
`config.json` mounted from the repo (see the `volumes:` above). `config.json`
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

## Deploying in Portainer 🐳

Two ways to deploy, same result.

**A — `docker compose` (recommended).** Same commands as the CLI, just run
them against the cloned repo folder. `config.json` is mounted the same way;
nothing to paste.

**B — Portainer "Compose" / inline deploy (no clone needed).** Paste the whole
compose file into Portainer's compose editor. Two absolute paths are already
set — just edit the parts after `/srv/grizzly-sms-fluxer/...` if your repo is elsewhere:

1. `build.context` → the folder holding the Dockerfile (the repo root). This is
   the fix for *"failed to read dockerfile: open Dockerfile: no such file or
   directory"* — Portainer otherwise builds from its own empty stack folder.
2. `volumes` → absolute host paths so the container can reach the repo and
   `config.json` (Portainer's inline editor can't use `./` relative paths).
3. Edit `config.json` in that repo folder and fill in the three secrets.
4. Deploy. It runs `docker compose up -d --build`.

The **Stack base directory** field — at the top of the stack form — is where
Portainer writes the compose and metadata. It can be left at the default; it
only holds Portainer's generated compose + metadata, never bot data. The bot
writes nothing at runtime — all output is stdout — so there is no data
directory to manage inside the container.

> The Compose file uses standard `docker build` syntax, so it works both as a
> Portainer Compose stack and with plain `docker compose up -d --build`.

### Where the image comes from

`docker-compose.yml` builds the image **locally from the Dockerfile** (`build:`)
— it does **not** pull anything from Docker Hub, GitHub Packages, or any other
registry. The three things Docker needs are:

1. The `Dockerfile`
2. `bot.py` and `requirements.txt` (sent as the build context)
3. The `docker-compose.yml` itself

…and they're all in this repo. In the **inline Portainer deploy** the
`build.context` path points Docker at those files on the host, so no clone is
needed.

**When you host this on GitHub in the future:** same behavior — Docker still
builds locally. The Dockerfile isn't shipped to a registry, so GitHub (or
Docker Hub) never needs to host the image for you. The only change is the clone
URL (for option A):

```bash
git clone https://github.com/BlackHelio/grizzly-sms-fluxer.git
cd grizzly-sms-fluxer
docker compose up -d --build
```

(The compose file is identical either way — `build:` always builds from
what's checked out. For inline Portainer just edit the paths.)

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

| Key | Required | Default | Description |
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

Two bind mounts in the compose — both use **absolute host paths** (Portainer's
inline editor can't use `./` relative paths):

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
