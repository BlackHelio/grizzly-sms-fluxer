# Grizzly SMS Fluxer Bot 🐻

A **Fluxer** bot (built on [`fluxer-py`](https://pypi.org/project/fluxer-py/) —
the function/decorator-based successor to `discord.py`) that polls the
**[Grizzly SMS](https://grizzlysms.com)** API for virtual phone numbers and
delivers them into a Fluxer channel.

## How it works

1. Connects to the Fluxer gateway via `fluxer.Bot`.
2. Listens for `!grizzly` commands in a configured text channel.
3. On `!grizzly wx 62 2.0` it opens a Grizzly SMS *number request* and polls
   `getNumber` until Grizzly returns a real number.
4. Each request runs on a background thread from a pool of `THREADS` slots, so
   the bot can fetch several numbers at once. When a request finishes (number
   acquired, price cap hit, or the request is cancelled) the bot posts back to
   the channel with the outcome — even after the original caller has moved on.
5. After every purchase the bot always posts the current account balance.
6. If the balance is too low to cover the requested price cap, the bot shows a
   `!grizzly topup` address and automatically retries once the balance is topped
   up (up to ~60s).

This mirrors the reference
[Grizzly SMS stock bot](https://github.com/ErwannCharlier/GrizzlySmsBot),
which polls the same endpoint, but swaps the ntfy webhook for a live Fluxer
front-end and implements the whole Grizzly SMS activation API instead of just
`getNumber`.

### Crypto top-up
Grizzly's `GetStaticCryptoWallet` endpoint returns a USDT (Tron) wallet address.
`!grizzly topup` shows it; the same address is shown automatically when the
balance is too low for a request. Funds are credited automatically for amounts
starting from 50 USD.

## Grizzly SMS API

- Endpoint: `https://api.grizzlysms.com/stubs/handler_api.php` (GET)
- Required param: `api_key`, `action`, `service`, `country`, `maxPrice`
- Response: `ACCESS_NUMBER:<activation_id>:<phone_number>` on success, or `NO_NUMBERS`
- Docs: <https://grizzlysms.com/docs> (also <https://grizzlysms.com/docs-old>)
- Top-up (crypto wallet): `https://api.grizzlysms.com/public/crypto/wallet?api_key=$api_key&coin=usdt&network=tron`
  (GET) → `{"wallet_address": "..."`. `coin`/`network` optional (defaults USDT/Tron).

## Usage

Commands in the Fluxer channel (default prefix `!grizzly`):

| Command | Description |
| --- | --- |
| `!grizzly wx` | Request a number for service `wx` (Apple) |
| `!grizzly wx 62` | ...for country code 62 |
| `!grizzly wx 62 2.0` | ...with a price cap of 2.0 |
| `!grizzly status2 583924716` | Fetch full SMS + code (JSON v2) |
| `!grizzly status 583924716` | Fetch activation status (`STATUS_OK:code`) |
| `!grizzly setstatus <id> <n>` | `-1` cancel, `1` ready, `3` wait-code, `6` complete, `8` cancel |
| `!grizzly balance` | Show account balance |
| `!grizzly services` | List available services |
| `!grizzly countries` | List supported countries |
| `!grizzly prices wx 62` | Show prices (optionally filtered by service/country) |
| `!grizzly topup` | Show a USDT (Tron) top-up address (also auto-shown when balance is low) |
| `!grizzly help` | Show help |
| `!grizzly stop` | Stop the bot (cancels active requests) |

## Configuration

Copy `.env.example` to `.env` and fill in values:

```bash
cp .env.example .env
# edit .env with your Grizzly + Fluxer credentials
```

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

## Run

```bash
uv venv
uv pip install -r requirements.txt
set -a; source .env; set +a
python bot.py
```

## Tests

```bash
uv pip install pytest
python -m pytest -q
```

## Notes

- **PyPI package** is `fluxer-py`; the **import** name is `fluxer`
  (`import fluxer`, `from fluxer import Bot, Intents`). Install with
  `pip install fluxer-py` (or `uv add fluxer-py`).
- fluxer.py uses prefix-command matching: `command_prefix="!"` + command name
  `grizzly` matches `!grizzly`. The prefix is configurable via `GRIZZLY_PREFIX`.
- Rate-limit responsibly; Grizzly may reject over-aggressive polling.
- Keep credentials out of git (`.gitignore` covers `.env`).

## License

MIT
