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

# 2. Create your config.json from the example and fill in the three real values
cp config.example.json config.json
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
both path on the left are yours to change (see `Volumes` below). Copy/paste this
block if you're deploying through Portainer, since that's the only place you
need to reproduce the file:

```yaml
services:
  grizzly-bot:
    # Built locally from Dockerfile + bot.py + requirements.txt (no registry pull).
    build:
      dockerfile: Dockerfile

    image: grizzly-sms-fluxer:latest
    container_name: grizzly-bot
    restart: unless-stopped

    # Mount the repo directory + config.json into the container.
    # Change the paths on the left to wherever your files actually live.
    volumes:
      - .:/repo
      - ./config.json:/app/config.json
```

## Config file (JSON) 📋

The bot reads **all** of its config from a JSON file. In Docker/Portainer that's
`config.json` mounted from the repo (see the `volumes:` above). Copy this block
to `config.json`, fill in the **three required** values, and leave the rest as
`config.example.json` has them — every other key has a sensible built-in
default (see `Configuration` below), so you never need to touch them.

```json
{
    "grizzly_api_key": "REPLACE_WITH_YOUR_GRIZZLY_API_KEY",
    "fluxer_token": "REPLACE_WITH_YOUR_FLUXER_BOT_TOKEN",
    "fluxer_channel_id": "REPLACE_WITH_YOUR_FLUXER_CHANNEL_ID"
}
```

A minimal file only needs the three required keys; anything you omit falls back
to the default. Secrets live in the git-ignored `config.json` (see
`.gitignore`), so credentials never hit the repo.

## Deploying in Portainer 🐳

Two ways to deploy, same result.

**A — `docker compose` (recommended).** Same commands as the CLI, just run
them against the cloned repo folder. `config.json` is mounted the same way;
nothing to paste.

**B — Portainer "Compose" deploy.** Portainer can deploy a Compose file from
a directory instead of a bare stack. To deploy through it:

1. Clone the repo (Portainer needs the actual files to build from).
2. In the compose, set the repo `volumes:` path to your repo folder — e.g.
   `/srv/grizzly/grizzly-sms-fluxer:/repo` — where the clone lives.
3. Copy `config.example.json` to `config.json` in that folder, paste it into
   the compose editor (as `./config.json:/app/config.json`), and fill in the
   three secrets.
4. Deploy. It runs `docker compose up -d --build`.

The **Stack base directory** field — at the top of the stack form — is where
Portainer writes the compose and metadata. Set it to e.g.

```
/opt/portainer/stacks/grizzly-sms-fluxer
```

That folder holds the generated compose file and stack metadata. The bot writes
nothing else at runtime — all output is stdout — so there is no data directory
to manage inside the container.

> The Compose file uses standard `docker build` syntax, so it works both as a
> Portainer Compose stack and with plain `docker compose up -d --build`.

### Where the image comes from

`docker-compose.yml` builds the image **locally from the Dockerfile in the
repo** (`build:`) — it does **not** pull anything from Docker Hub, GitHub
Packages, or any other registry. The three things Docker needs are:

1. The `Dockerfile`
2. `bot.py` and `requirements.txt` (sent as the build context)
3. The `docker-compose.yml` itself

…and they're all in this repo. That's why you deploy against the **cloned
repo** (the directory holding `Dockerfile` + `bot.py`), not a bare image name.

**When you host this on GitHub in the future:** same behavior — Docker still
builds locally from the cloned repo. The Dockerfile isn't shipped to a
registry, so GitHub (or Docker Hub) never needs to host the image for you. The
only change is the clone URL:

```bash
git clone https://github.com/BlackHelio/grizzly-sms-fluxer.git
cd grizzly-sms-fluxer
docker compose up -d --build
```

(The compose file is identical either way — `build:` always builds from
what's checked out.)

## Quick start (bare)

Prefer to run it on your host? Copy the example config, fill in the three
values, and go.

```bash
cp config.example.json config.json
$EDITOR config.json
python bot.py
```

## Configuration

Only **three** keys are needed to run the bot — the rest have sensible
built-in defaults in the code, so you can leave them entirely alone. The
`config.json` file lives in the repo (git-ignored), mounted into the
container by `docker-compose.yml`.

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

Two bind mounts in the compose:

```yaml
volumes:
  - .:/repo            # the repo directory (bot.py, Dockerfile, config.json)
  - ./config.json:/app/config.json   # your config file
```

The paths on the left are yours to change — point them at wherever your repo
folder and `config.json` actually live, e.g.:

```yaml
volumes:
  - /srv/grizzly/grizzly-sms-fluxer:/repo
  - /srv/grizzly/grizzly-sms-fluxer/config.json:/app/config.json
```

That's the only volume — the bot is stateless, so there's nothing else to
mount. `config.json` is git-ignored, so the secrets inside never enter the repo.

## Notes

- The **PyPI package** is `fluxer-py`; the **import** name is `fluxer`
  (`import fluxer`, `from fluxer import Bot, Intents`).
- fluxer uses prefix-command matching: `command_prefix="!"` + command name
  `grizzly` matches `!grizzly`. The prefix is configurable via `grizzly_prefix`.
- Rate-limit responsibly; Grizzly may reject over-aggressive polling.
- Keep secrets out of git (`.gitignore` covers `config.json` and `.env`).

## License

MIT
