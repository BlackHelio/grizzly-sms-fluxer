"""
Grizzly SMS Fluxer Bot
=======================

A [Fluxer](https://fluxer.app) bot (built on [`fluxer-py`](https://pypi.org/project/fluxer-py/),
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
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from dataclasses import dataclass
from typing import Optional

import fluxer
import requests
from fluxer import Bot, Intents

LOG = logging.getLogger("grizzly-fluxer")

# Where the bot looks for its config: `config.json` sitting next to bot.py.
# In Docker/Portainer the repo is mounted so config.json lands in /app beside
# bot.py (see docker-compose.yml). The path is editable.
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# Built-in defaults. Any key omitted from the config file falls back to this,
# so a minimal config file only needs the three required values.
DEFAULT_CONFIG = {
    "grizzly_api_key": "",
    "fluxer_token": "",
    "fluxer_channel_id": "",
    "grizzly_api_url": "https://api.grizzlysms.com/stubs/handler_api.php",
    "grizzly_crypto_wallet_url": "https://api.grizzlysms.com/public/crypto/wallet",
    "grizzly_prefix": "!grizzly",
    "grizzly_default_country": "",
    "grizzly_max_price": "999",
    "threads": 2,
    "poll_interval": 1.0,
    "request_timeout_seconds": 10.0,
    "max_request_interval": 5.0,
    "log_level": "INFO",
}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Config:
    grizzly_api_key: str
    fluxer_token: str
    fluxer_channel_id: str
    grizzly_api_url: str
    grizzly_crypto_wallet_url: str
    poll_interval: float
    request_timeout: float
    max_request_interval: float
    workers: int
    command_prefix: str = "!"
    command_name: str = "grizzly"
    default_country: str = ""
    max_price_default: str = "999"
    log_level: str = "INFO"

    @classmethod
    def from_file(cls, path: str = CONFIG_PATH) -> "Config":
        if not os.path.isfile(path):
            raise FileNotFoundError(f"config file not found: {path}")
        try:
            with open(path, encoding="utf-8") as fh:
                user_config = json.load(fh)
        except json.JSONDecodeError as e:
            raise ValueError(f"config file is not valid JSON: {e}") from e
        if not isinstance(user_config, dict):
            raise ValueError("config file must contain a JSON object")

        merged = {**DEFAULT_CONFIG, **user_config}

        # fluxer matches on command_prefix + command_name. Parse GRIZZLY_PREFIX
        # (default "!grizzly"): leading punctuation is the prefix, the rest is
        # the command name. Handles both "!" + "grizzly" and "prefix name" forms.
        grizzly_prefix = str(merged.get("grizzly_prefix") or "!grizzly").strip()
        if " " in grizzly_prefix:
            command_prefix, command_name = grizzly_prefix.split(None, 1)
        else:
            stripped = grizzly_prefix.lstrip(".,;:!@#")
            command_prefix = grizzly_prefix[: len(grizzly_prefix) - len(stripped)] or "!"
            command_name = stripped or "grizzly"
        command_name = command_name.strip(".,;:@") or "grizzly"

        try:
            cfg = cls(
                grizzly_api_key=str(merged["grizzly_api_key"]).strip(),
                fluxer_token=str(merged["fluxer_token"]).strip(),
                fluxer_channel_id=str(merged["fluxer_channel_id"]).strip(),
                grizzly_api_url=str(merged["grizzly_api_url"]),
                grizzly_crypto_wallet_url=str(merged["grizzly_crypto_wallet_url"]),
                command_prefix=command_prefix,
                command_name=command_name,
                default_country=str(merged["grizzly_default_country"]),
                max_price_default=str(merged["grizzly_max_price"]),
                poll_interval=float(merged["poll_interval"]),
                request_timeout=float(merged["request_timeout_seconds"]),
                max_request_interval=float(merged["max_request_interval"]),
                workers=int(merged["threads"]),
                log_level=str(merged["log_level"]),
            )
        except (ValueError, TypeError) as e:
            raise ValueError(f"invalid config file value: {e}") from e

        missing = [k for k in ("grizzly_api_key", "fluxer_token", "fluxer_channel_id")
                   if not getattr(cfg, k)]
        if missing:
            raise ValueError(f"missing required config values: {', '.join(missing)}")
        return cfg


# ---------------------------------------------------------------------------
# Grizzly SMS client
# ---------------------------------------------------------------------------
class GrizzlyClient:
    """Client for the Grizzly SMS activation API.

    The endpoint is ``handler_api.php`` (GET). Every action takes ``api_key``
    and the action-specific params. Responses are either ``KEY:VALUE`` text
    (``getNumber``/``getStatus``/``getStatusV2``/``getBalance``/``setStatus``) or
    JSON (``getPrices``/``getServicesList``/``getCountries``).
    """

    def __init__(self, api_key: str, api_url: str, timeout: float,
                 crypto_wallet_url: str = DEFAULT_CONFIG["grizzly_crypto_wallet_url"]):
        self.api_key = api_key
        self.api_url = api_url
        self.crypto_wallet_url = crypto_wallet_url
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "grizzly-sms-fluxer/2.0"})
        self.service = ""
        self.country = ""
        self.max_price = ""
        self.provider_ids: Optional[str] = None

    def set_target(self, service: str, country: str, max_price: str,
                   provider_ids: Optional[str] = None) -> None:
        self.service = service
        self.country = country
        self.max_price = max_price
        self.provider_ids = provider_ids

    # -- low level ---------------------------------------------------------
    def _get(self, action: str, extra_params: Optional[dict] = None) -> dict:
        params = {"api_key": self.api_key, "action": action}
        params.update(extra_params or {})
        resp = self.session.get(self.api_url, params=params, timeout=self.timeout)
        resp.raise_for_status()
        return self._parse_response(resp.text)

    @staticmethod
    def _parse_response(text: str):
        """Parse a Grizzly response: JSON when it looks like JSON, else text."""
        text = text.strip()
        if text.startswith("{"):
            try:
                return {"json": json.loads(text)}
            except json.JSONDecodeError as e:
                return {"text": text, "error": f"bad_json:{e}"}
        return {"text": text}

    @staticmethod
    def _ok(text: str) -> str:
        """Return the body if it looks like a success, else a short error tag."""
        if text is None:
            return ""
        text = text.strip()
        if text.startswith(("BAD_", "NO_", "ERROR", "INSUFFICIENT", "SERVICE_")):
            return text
        return text

    def close(self) -> None:
        self.session.close()

    # -- getNumber (number request + parse) --------------------------------
    @property
    def params(self) -> dict[str, str]:
        params = {
            "api_key": self.api_key,
            "action": "getNumber",
            "service": self.service,
            "country": self.country,
            "maxPrice": self.max_price,
        }
        if self.provider_ids:
            params["providerIds"] = self.provider_ids
        return params

    def fetch(self) -> str:
        resp = self.session.get(self.api_url, params=self.params,
                                timeout=self.timeout)
        resp.raise_for_status()
        return resp.text.strip()

    @staticmethod
    def parse(body: str) -> Optional[tuple[str, str]]:
        """Return ``(activation_id, phone_number)`` or ``None``."""
        parts = body.split(":", 2)
        if len(parts) == 3 and parts[0] == "ACCESS_NUMBER" and all(parts[1:]):
            return parts[1], parts[2]
        return None

    # -- getServicesList / getCountries ------------------------------------
    def get_services(self) -> list[dict]:
        res = self._get("getServicesList")
        return res.get("json", {}).get("services", [])

    def get_countries(self) -> list[dict]:
        res = self._get("getCountries")
        return res.get("json", {}).get("countries", [])

    # -- getPrices (by country) --------------------------------------------
    def get_prices(self, service: str = "", country: str = "") -> dict:
        params = {}
        if service:
            params["service"] = service
        if country:
            params["country"] = country
        res = self._get("getPrices", params)
        return res.get("json", {})

    # -- getBalance --------------------------------------------------------
    def get_balance(self) -> str:
        res = self._get("getBalance")
        return res.get("text", "")

    def get_balance_float(self) -> float:
        """Balance as a float; ``-1.0`` on any error."""
        raw = self.get_balance()
        if ":" not in raw:
            return -1.0
        try:
            return float(raw.split(":", 1)[1])
        except (ValueError, IndexError):
            return -1.0

    # -- getStatus / getStatusV2 ------------------------------------------
    def get_status(self, activation_id: str) -> str:
        res = self._get("getStatus", {"id": activation_id})
        return res.get("text", "")

    def get_status_v2(self, activation_id: str) -> dict:
        return self._get("getStatusV2", {"id": activation_id})

    def get_status_code(self, activation_id: str) -> str:
        """Short status label from getStatus (e.g. ``STATUS_OK:code``)."""
        res = self._get("getStatus", {"id": activation_id})
        return res.get("text", "")

    def get_status_v2_detail(self, activation_id: str) -> dict:
        """Full status from getStatusV2 (verification type, code, SMS text)."""
        return self._get("getStatusV2", {"id": activation_id})

    # -- setStatus ---------------------------------------------------------
    def set_status(self, activation_id: str, status: str) -> str:
        res = self._get("setStatus", {"id": activation_id, "status": status})
        return res.get("text", "")

    # -- crypto topup ------------------------------------------------------
    def get_crypto_wallet(self, coin: str = "usdt", network: str = "tron") -> str:
        """Return the top-up crypto address (e.g. ``TReiqL2AkD1euTgjX...``)."""
        params = {"api_key": self.api_key, "coin": coin, "network": network}
        resp = self.session.get(self.crypto_wallet_url, params=params,
                                timeout=self.timeout)
        resp.raise_for_status()
        data = json.loads(resp.text)
        return data.get("wallet_address", "")


# ---------------------------------------------------------------------------
# Number acquisition (async poller off the event loop)
# ---------------------------------------------------------------------------
@dataclass
class Acquisition:
    activation_id: str = ""
    phone_number: str = ""
    service: str = ""
    country: str = ""
    poll_count: int = 0
    error: Optional[str] = None


async def _poll_loop(grizzly: GrizzlyClient, config: Config) -> Acquisition:
    """Poll Grizzly until a number is acquired or the outer timeout cancels us.

    ``NO_NUMBERS`` (and any other non-terminal body) is transient: Grizzly keeps
    the request open and returns a number on a later poll, so we keep polling.
    The hard timeout is imposed by :func:`acquire` (``asyncio.wait_for``), which
    cancels this coroutine when ``cap`` elapses.
    """
    sleep_time = config.poll_interval
    poll_count = 0
    while True:
        try:
            body = await asyncio.to_thread(grizzly.fetch)
            poll_count += 1
            parsed = GrizzlyClient.parse(body)
            if parsed:
                LOG.info("acquired activation=%s number=%s (polls=%d)",
                         parsed[0], parsed[1], poll_count)
                return Acquisition(parsed[0], parsed[1], service=grizzly.service,
                                   country=grizzly.country, poll_count=poll_count)
            if body == "NO_NUMBERS":
                LOG.debug("no numbers yet (poll %d); continuing", poll_count)
        except Exception as e:  # noqa: BLE001 — report any failure type
            LOG.warning("poll %d failed: %s", poll_count, e)
        await asyncio.sleep(min(sleep_time, config.max_request_interval))


async def acquire(grizzly: GrizzlyClient, config: Config,
                  cap: float = 120.0) -> Acquisition:
    """Poll Grizzly until a number is acquired or the timeout elapses.

    Blocking HTTP runs via :func:`asyncio.to_thread` so the event loop stays
    responsive. ``asyncio.wait_for`` imposes the hard ``cap`` and cancels the
    underlying poll coroutine on timeout.
    """
    try:
        return await asyncio.wait_for(_poll_loop(grizzly, config), timeout=cap)
    except asyncio.TimeoutError:
        return Acquisition(error="timeout", service=grizzly.service,
                           country=grizzly.country)


# ---------------------------------------------------------------------------
# Grizzly bot (fluxer-py based)
# ---------------------------------------------------------------------------
class GrizzlyBot:
    def __init__(self, config: Config):
        self.config = config
        self.grizzly = GrizzlyClient(
            config.grizzly_api_key, config.grizzly_api_url, config.request_timeout,
            crypto_wallet_url=config.grizzly_crypto_wallet_url,
        )
        self.bot = Bot(command_prefix=config.command_prefix,
                       intents=Intents.default() | Intents.MESSAGE_CONTENT)
        # Bounded pool: at most ``workers`` acquisitions running at once. Each
        # running slot corresponds to one active number request.
        self._sem = asyncio.Semaphore(config.workers)
        self._stop_requested = False
        self._register(config.command_name)

    def _register(self, command_name: str) -> None:
        @self.bot.command(command_name)
        async def grizzly(ctx) -> None:
            # ctx is a Message; ctx.content is the full "!grizzly ..." text.
            tokens = ctx.content.split()
            if len(tokens) < 2:  # bare prefix/command with no args
                await ctx.send(self.help_text())
                return
            # tokens[1] is either a subcommand (help/stop) or the service name.
            sub = tokens[1].lower()
            if sub in ("help", "?"):
                await ctx.send(self.help_text())
                return
            if sub == "stop":
                self._cmd_stop(ctx)
                return
            if sub == "balance":
                await self._cmd_balance(ctx)
                return
            if sub == "services":
                await self._cmd_services(ctx)
                return
            if sub == "countries":
                await self._cmd_countries(ctx)
                return
            if sub == "prices":
                await self._cmd_prices(ctx, tokens[2:])
                return
            if sub in ("status", "status2"):
                await self._cmd_status(ctx, sub, tokens[2:])
                return
            if sub == "setstatus":
                await self._cmd_setstatus(ctx, tokens[2:])
                return
            if sub == "topup":
                await self._cmd_topup(ctx, tokens[2:])
                return
            # !grizzly <service> [<country>] [<max_price>]
            service = tokens[1]
            country = tokens[2] if len(tokens) > 2 else "country"
            max_price = tokens[3] if len(tokens) > 3 else ""
            await self._start_acquisition(ctx, service, country, max_price)

    # -- static help -------------------------------------------------------
    @staticmethod
    def help_text() -> str:
        return (
            "**Grizzly SMS Commands**\n"
            "- `!grizzly <service>` - request a number (e.g. `wx`)\n"
            "- `!grizzly <service> <country>` - request for a specific country\n"
            "- `!grizzly <service> <country> <max_price>` - cap the price (e.g. `2.0`)\n"
            "- `!grizzly status2 <activation_id>` - fetch full SMS + code (JSON v2)\n"
            "- `!grizzly status <activation_id>` - fetch activation status\n"
            "- `!grizzly setstatus <id> <status>` - -1 cancel, 1 ready, 3 wait-code,\n"
            "  6 complete, 8 cancel\n"
            "- `!grizzly balance` - show account balance\n"
            "- `!grizzly services` - list available services\n"
            "- `!grizzly countries` - list supported countries\n"
            "- `!grizzly prices [<service> [<country>]]` - show prices by country\n"
            "- `!grizzly topup` - show a USDT (Tron) top-up address\n"
            "- `!grizzly stop` - cancel active number requests\n"
            ""
            "Example: `!grizzly wx 62 2.0`\n"
        )

    # -- acquisition -------------------------------------------------------
    async def _start_acquisition(self, ctx, service: str, country: str,
                                 max_price: str) -> None:
        cap = float(max_price or self.config.max_price_default)
        # Take a pool slot; if the bot is stopped, bail out.
        if self._stop_requested:
            await ctx.send("⏹️ Bot is stopping — request not started.")
            return
        await self._sem.acquire()
        if self._stop_requested:
            self._sem.release()
            await ctx.send("⏹️ Bot is stopping — request not started.")
            return
        self.grizzly.set_target(
            service,
            country if country != "country" else self.config.default_country,
            str(cap),
        )

        # Balance gate: if we cannot even cover the price cap, tell the user to
        # top up and show the address. No auto-retry — they re-run later.
        try:
            balance = await asyncio.to_thread(self.grizzly.get_balance_float)
        except requests.RequestException as e:
            self._sem.release()
            await ctx.send(f"❌ balance check failed: {e}")
            return

        if balance < cap:
            self._sem.release()
            await ctx.send(
                f"⚠️ Balance is `{balance:.2f}`, the requested price cap is "
                f"`{cap:.2f}` — not enough to request a number right now."
            )
            await self._cmd_topup(ctx)
            return

        await ctx.send(
            f"🔄 Requesting number for `{service}`"
            + (f" (country {country}, max {max_price})" if country or max_price else "")
            + f" — @{ctx.author.username}"
        )

        acquisition = await acquire(self.grizzly, self.config, cap=cap)
        # Always release the slot, then post back.
        self._sem.release()
        if acquisition.error is None:
            await self._post_number(acquisition)
        else:
            await self._post_error(acquisition, cap)

    # -- post-back helpers -------------------------------------------------
    async def _post_number(self, acquisition) -> None:
        await self._safe_post(
            f"✅ **Number acquired**\\n"
            f"Service: `{acquisition.service}`\\n"
            f"Activation: `{acquisition.activation_id}`\\n"
            f"Phone: `{acquisition.phone_number}`\\n"
            f"(polled {acquisition.poll_count} time(s))"
        )
        await self._post_balance()

    async def _post_error(self, acquisition, cap) -> None:
        await self._safe_post(
            f"❌ Could not acquire number for `{acquisition.service}` "
            f"(id {acquisition.activation_id or 'n/a'}): {acquisition.error}"
        )
        await self._post_balance()

    async def _post_balance(self) -> None:
        try:
            raw = await asyncio.to_thread(self.grizzly.get_balance)
        except requests.RequestException:
            return
        await self._safe_post(f"💰 Current balance: `{raw}`")

    async def _safe_post(self, text: str) -> None:
        """Post to the channel, recovering from a closed bot connection.

        The original command's ctx is gone once a thread completes, so we post
        by channel ID: fetch the channel and call its ``send``.
        """
        try:
            channel = await self.bot.fetch_channel(self.config.fluxer_channel_id)
            await channel.send(content=text)
        except Exception as e:  # noqa: BLE001 — never crash the thread on a post
            LOG.warning("post to channel failed: %s", e)

    # -- stop --------------------------------------------------------------
    def _cmd_stop(self, ctx) -> None:
        self._stop_requested = True
        try:
            asyncio.get_running_loop().stop()
        except RuntimeError:
            pass

    # -- auxiliary commands ------------------------------------------------
    async def _cmd_balance(self, ctx) -> None:
        try:
            raw = await asyncio.to_thread(self.grizzly.get_balance)
        except requests.RequestException as e:
            await ctx.send(f"❌ balance request failed: {e}")
            return
        await ctx.send(f"💰 Balance: `{raw}`")

    async def _cmd_services(self, ctx) -> None:
        try:
            services = await asyncio.to_thread(self.grizzly.get_services)
        except requests.RequestException as e:
            await ctx.send(f"❌ services request failed: {e}")
            return
        names = ", ".join(f"{s.get('code')}({s.get('name')})" for s in services[:50])
        await ctx.send(f"📋 Services ({len(services)}): `{names}`")

    async def _cmd_countries(self, ctx) -> None:
        try:
            countries = await asyncio.to_thread(self.grizzly.get_countries)
        except requests.RequestException as e:
            await ctx.send(f"❌ countries request failed: {e}")
            return
        codes = ", ".join(str(c.get("id")) for c in countries[:50])
        await ctx.send(f"🌍 Countries ({len(countries)}): `{codes}`")

    async def _cmd_prices(self, ctx, args) -> None:
        service = args[0] if len(args) > 0 else ""
        country = args[1] if len(args) > 1 else ""
        try:
            prices = await asyncio.to_thread(self.grizzly.get_prices, service, country)
        except requests.RequestException as e:
            await ctx.send(f"❌ prices request failed: {e}")
            return
        await ctx.send(f"💵 Prices: `{json.dumps(prices)}`")

    async def _cmd_status(self, ctx, variant, args) -> None:
        activation_id = args[0] if args else ""
        if not activation_id:
            await ctx.send("Provide an activation id: `!grizzly status2 12345`")
            return
        try:
            if variant == "status2":
                res = await asyncio.to_thread(self.grizzly.get_status_v2, activation_id)
                await ctx.send(f"📨 Status v2 (id {activation_id}):"
                               f" `{json.dumps(res.get('json', res))}`")
            else:
                status = await asyncio.to_thread(self.grizzly.get_status, activation_id)
                await ctx.send(f"📨 Status (id {activation_id}): `{status}`")
        except requests.RequestException as e:
            await ctx.send(f"❌ status request failed: {e}")

    async def _cmd_setstatus(self, ctx, args) -> None:
        if len(args) < 2:
            await ctx.send("Provide id and status: `!grizzly setstatus <id> <1|3|6>`")
            return
        activation_id, status = args[0], args[1]
        if status not in ("-1", "1", "3", "6", "8"):
            await ctx.send("Status must be one of -1, 1, 3, 6, 8.")
            return
        try:
            res = await asyncio.to_thread(self.grizzly.set_status, activation_id, status)
        except requests.RequestException as e:
            await ctx.send(f"❌ setstatus request failed: {e}")
            return
        await ctx.send(f"🔄 setStatus ({activation_id}/{status}): `{res}`")

    async def _cmd_topup(self, ctx, args=None) -> None:
        coin = args[0] if args and len(args) > 0 else "usdt"
        network = args[1] if args and len(args) > 1 else "tron"
        try:
            address = await asyncio.to_thread(self.grizzly.get_crypto_wallet, coin, network)
        except requests.RequestException as e:
            await ctx.send(f"❌ topup request failed: {e}")
            return
        if not address:
            await ctx.send("❌ Could not retrieve a top-up address right now.")
            return
        await ctx.send(
            f"💳 Top up your balance with **{coin.upper()}** on the **{network.upper()}** network:\n"
            f"`{address}`:\n\n"
            "Funds are credited automatically for amounts starting from 50 USD."
        )

    # -- runtime -----------------------------------------------------------
    def run(self) -> None:
        # Initialise the stop flag before the event loop starts.
        self._stop_requested = False
        logging.basicConfig(
            level=self.config.log_level,
            format="%(asctime)s | %(levelname)s | %(threadName)s | %(message)s",
        )
        LOG.info("starting: default country=%s price=%s workers=%d",
                 self.config.default_country, self.config.max_price_default,
                 self.config.workers)

        def shutdown(_sig, _frame) -> None:
            LOG.info("shutdown requested")
            self._stop_requested = True
            try:
                asyncio.get_running_loop().stop()
            except RuntimeError:
                pass

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)

        LOG.info("connecting to fluxer gateway...")
        self.bot.run(self.config.fluxer_token)
        self.grizzly.close()


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main() -> int:
    try:
        cfg = Config.from_file()
    except (ValueError, OSError) as exc:
        LOG.error("startup failed: %s", exc)
        return 2

    GrizzlyBot(cfg).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
