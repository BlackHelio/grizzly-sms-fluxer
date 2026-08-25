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
4. Posts the acquired number + activation ID back into the Fluxer channel.

This mirrors the reference
[Grizzly SMS stock bot](https://github.com/ErwannCharlier/GrizzlySmsBot),
which polls the same endpoint, but swaps the ntfy webhook for a live Fluxer
front-end.

## Grizzly SMS API

- Endpoint: `https://api.grizzlysms.com/stubs/handler_api.php` (GET)
- Required param: `api_key`, `action`, `service`, `country`, `maxPrice`
- Response: `ACCESS_NUMBER:<activation_id>:<phone_number>` on success, or `NO_NUMBERS`
- Docs: <https://grizzlysms.com/docs> (also <https://grizzlysms.com/docs-old>)

## Usage

Commands in the Fluxer channel (default prefix `!grizzly`):

| Command | Description |
| --- | --- |
| `!grizzly wx` | Request a number for service `wx` (Apple) |
| `!grizzly wx 62` | ...for country code 62 |
| `!grizzly wx 62 2.0` | ...with a price cap of 2.0 |
| `!grizzly help` | Show help |
| `!grizzly stop` | Stop active requests |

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
