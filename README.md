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

Clone the repo, create `.env`, and go. Everything the bot needs is built locally
from these files — nothing is fetched from a registry.

```bash
# 1. Get the code
git clone https://github.com/BlackHelio/grizzly-sms-fluxer.git
cd grizzly-sms-fluxer

# 2. Create your .env from the example and fill in the three real values
cp .env.example .env
$EDITOR .env

# 3. Build + start (detach)
docker compose up -d --build

# 4. Watch logs, stop, update
docker compose logs -f grizzly-bot
docker compose down
# next update: git pull && docker compose up -d --build
```

That's it — the bot runs as `grizzly-bot`, with all of its config coming from
`.env` via `env_file:` in `docker-compose.yml`.

## The Compose File 📋

The real, up-to-date compose file lives in the repo at `docker-compose.yml` —
you don't need to create it manually; the Quick start and Portainer deploy both
use it. It's shown here for reference so you can see what gets built.

The one part that matters outside the repo is the **build context**
(`build: context:` in the file) — it tells Docker / Portainer *where the repo
files are*. It defaults to the current directory (`.`), i.e. the folder holding
`docker-compose.yml`. If you keep the repo somewhere other than where you run
`docker compose`, override it via the `REPO_DIR` env var:

```bash
export REPO_DIR=/srv/grizzly/grizzly-sms-fluxer
docker compose up -d --build
```

If you're deploying through Portainer (see below), copy/paste this block in —
it's the only place the file needs to be reproduced, and you'll want to set
`build: context` to your repo path there:

```yaml
services:
  grizzly-bot:
    # build context = directory holding the Dockerfile + bot.py + requirements.txt
    build:
      context: ${REPO_DIR:-.}
      dockerfile: Dockerfile

    image: grizzly-sms-fluxer:latest
    container_name: grizzly-bot
    restart: unless-stopped

    # secrets + config loaded from .env (git-ignored) — recommended
    env_file:
      - .env

    # OPTIONAL: mount a host directory to capture logs.
    # The bot is stateless and writes nothing at runtime other than stdout,
    # so this volume is not required — remove it if you don't need it.
    volumes:
      - ./logs:/var/log/grizzly

    # --- ALTERNATIVE to env_file: uncomment these three and DELETE the env_file: block above.
    # Do NOT use both env_file and environment together.
    # environment:
    #   - GRIZZLY_API_KEY=REPLACE_WITH_YOUR_GRIZZLY_API_KEY
    #   - FLUXER_TOKEN=REPLACE_WITH_YOUR_FLUXER_BOT_TOKEN
    #   - FLUXER_CHANNEL_ID=REPLACE_WITH_YOUR_FLUXER_CHANNEL_ID
```

## Credentials (env) 📋

The bot reads all of its config from the environment. In Docker/Portainer that
comes from the `.env` file (see `env_file:` above). Copy this block to `.env`,
fill in the **three required** values, and leave the rest as-is — every other
variable has a sensible built-in default (see `Configuration` below), so you
never need to touch them.

```
GRIZZLY_API_KEY=REPLACE_WITH_YOUR_GRIZZLY_API_KEY
FLUXER_TOKEN=REPLACE_WITH_YOUR_FLUXER_BOT_TOKEN
FLUXER_CHANNEL_ID=REPLACE_WITH_YOUR_FLUXER_CHANNEL_ID
```

## Deploying in Portainer 🐳

Two ways to deploy, same result.

**A — `docker compose` (recommended).** Same commands as the CLI, just run
them against the cloned repo folder. `.env` is loaded the same way; nothing to
paste.

**B — Portainer "Compose" deploy.** Portainer can deploy a Compose file from
a directory instead of a bare stack. To deploy through it:

1. Clone the repo (Portainer needs the actual files to build from).
2. Point the compose at them — set `build: context` to the repo path (or use
   the `REPO_DIR` env var; see `The Compose File` above).
3. Paste the compose block from `The Compose File` into Portainer's compose
   editor and fill in the three secrets in `.env`.
4. Deploy. It runs `docker compose up -d --build`.

> **Note:** the legacy Swarm **stack** deploy in Portainer does **not**
> support `env_file`, so secrets won't load there. Use method A, or Portainer's
> newer **Compose** (non-Swarm) stack deploy. Your `build:` compose is
> standalone Compose, which is why `env_file:` works.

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
repo** (`build: .`) — it does **not** pull anything from Docker Hub, GitHub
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

(The compose file is identical either way — `build: .` always builds from
what's checked out.)

## Quick start (bare)

Prefer to run it on your host?

```bash
uv pip install -r requirements.txt
export GRIZZLY_API_KEY=... FLUXER_TOKEN=... FLUXER_CHANNEL_ID=...
python bot.py
```

## Configuration

Only **three** variables are needed to run the bot — the rest have sensible
built-in defaults in the code, so you can leave them entirely alone. In
Docker/Portainer they come from the `.env` file (loaded via `env_file:` in
`docker-compose.yml`); in the bare section they're `export`ed before
`python bot.py`.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `GRIZZLY_API_KEY` | yes | — | Grizzly SMS API key |
| `FLUXER_TOKEN` | yes | — | Fluxer bot token |
| `FLUXER_CHANNEL_ID` | yes | — | Fluxer text channel for commands + results |
| `GRIZZLY_PREFIX` | no | `!grizzly` | Command prefix |
| `GRIZZLY_API_URL` | no | Grizzly default | Override the Grizzly API endpoint |
| `GRIZZLY_CRYPTO_WALLET_URL` | no | Grizzly default | Override the crypto wallet endpoint |
| `GRIZZLY_DEFAULT_COUNTRY` | no | none | Default country code |
| `GRIZZLY_MAX_PRICE` | no | `999` | Default price cap |
| `THREADS` | no | `2` | Background pollers (concurrent requests) |
| `POLL_INTERVAL` | no | `1.0` | Seconds between Grizzly polls |
| `REQUEST_TIMEOUT_SECONDS` | no | `10` | HTTP timeout |
| `MAX_REQUEST_INTERVAL` | no | `5` | Max pause after an HTTP error |
| `LOG_LEVEL` | no | `INFO` | `INFO` or `DEBUG` |

> You only need to fill in the first three. The others are listed here for
> reference; leave them commented out unless you have a reason to override.

## Volumes

The bot is **stateless** — it writes nothing at runtime, all output is stdout.
The compose file ships with an *optional* bind mount to capture stdout/stderr
to `./logs` on the host:

```yaml
volumes:
  - ./logs:/var/log/grizzly
```

It's not required. Remove it if you'd rather have logs only in `docker compose
logs`. If you use it, the `logs/` directory is created on the host automatically.

## Notes

- The **PyPI package** is `fluxer-py`; the **import** name is `fluxer`
  (`import fluxer`, `from fluxer import Bot, Intents`).
- fluxer uses prefix-command matching: `command_prefix="!"` + command name
  `grizzly` matches `!grizzly`. The prefix is configurable via `GRIZZLY_PREFIX`.
- Rate-limit responsibly; Grizzly may reject over-aggressive polling.
- Keep credentials out of git (`.gitignore` covers `.env`).

## License

MIT
