"""
Grizzly SMS Fluxer Bot
=======================

A [Fluxer](https://fluxer.app) bot (built on [`fluxer-py`](https://pypi.org/project/fluxer-py/),
the function/decorator-based successor to `discord.py`) that polls the
**[Grizzly SMS](https://grizzlysms.com)** API for virtual phone numbers and
delivers them into a Fluxer channel.

The PyPI package name is ``fluxer-py`` but the *import* name is ``fluxer``::

    import fluxer
    from fluxer import Bot, Intents

This mirrors the reference Grizzly SMS stock bot
(https://github.com/ErwannCharlier/GrizzlySmsBot) which polls the same endpoint,
but swaps the ntfy webhook for a live Fluxer front-end.

Workflow
--------
1. Connect to the Fluxer gateway via ``fluxer.Bot`` (async).
2. Register ``!grizzly`` style commands on a text channel.
3. On ``!grizzly <service>`` (optionally ``<country> <max_price>``), open a
   Grizzly SMS "number request" and poll ``getNumber`` until Grizzly returns a
   real phone number (``ACCESS_NUMBER:<activation_id>:<phone_number>``).
4. Post the acquired number back into the Fluxer channel.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from dataclasses import dataclass
from typing import Optional

import fluxer
import requests
from fluxer import Bot, Intents

LOG = logging.getLogger("grizzly-fluxer")
GRIZZLY_API_URL = os.environ.get(
    "GRIZZLY_API_URL", "https://api.grizzlysms.com/stubs/handler_api.php"
)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def _env_required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def _env_int(name: str, minimum: int = 1) -> int:
    value = int(os.environ.get(name, minimum))
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _env_float(name: str, minimum: float = 0.1) -> float:
    value = float(os.environ.get(name, minimum))
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


@dataclass(frozen=True)
class Config:
    grizzly_api_key: str
    fluxer_token: str
    fluxer_channel_id: str
    grizzly_api_url: str
    poll_interval: float
    request_timeout: float
    max_request_interval: float
    workers: int
    command_prefix: str = "!"
    command_name: str = "grizzly"
    default_country: str = ""
    max_price_default: str = "999"

    @classmethod
    def from_env(cls) -> "Config":
        # fluxer matches on command_prefix + command_name. Parse GRIZZLY_PREFIX
        # (default "!grizzly"): leading punctuation is the prefix, the rest is
        # the command name. Handles both "!" + "grizzly" and "prefix name" forms.
        grizzly_prefix = os.environ.get("GRIZZLY_PREFIX", "!grizzly").strip() or "!grizzly"
        if " " in grizzly_prefix:
            command_prefix, command_name = grizzly_prefix.split(None, 1)
        else:
            stripped = grizzly_prefix.lstrip(".,;:!@#")
            command_prefix = grizzly_prefix[: len(grizzly_prefix) - len(stripped)] or "!"
            command_name = stripped or "grizzly"
        command_name = command_name.strip(".,;:@") or "grizzly"
        return cls(
            grizzly_api_key=_env_required("GRIZZLY_API_KEY"),
            fluxer_token=_env_required("FLUXER_TOKEN"),
            fluxer_channel_id=_env_required("FLUXER_CHANNEL_ID"),
            command_prefix=command_prefix,
            command_name=command_name,
            grizzly_api_url=os.environ.get("GRIZZLY_API_URL", GRIZZLY_API_URL),
            poll_interval=_env_float("POLL_INTERVAL", 1.0),
            request_timeout=_env_float("REQUEST_TIMEOUT_SECONDS", 10.0),
            max_request_interval=_env_float("MAX_REQUEST_INTERVAL", 5.0),
            workers=_env_int("THREADS", 2),
            default_country=os.environ.get("GRIZZLY_DEFAULT_COUNTRY", ""),
            max_price_default=os.environ.get("GRIZZLY_MAX_PRICE", "999"),
        )


# ---------------------------------------------------------------------------
# Grizzly SMS client
# ---------------------------------------------------------------------------
class GrizzlyClient:
    """Thin wrapper over the Grizzly SMS ``getNumber`` polling endpoint."""

    def __init__(self, api_key: str, api_url: str, timeout: float):
        self.api_key = api_key
        self.api_url = api_url
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "grizzly-sms-fluxer/1.0"})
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

    def close(self) -> None:
        self.session.close()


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


# ---------------------------------------------------------------------------
# Grizzly bot (fluxer-py based)
# ---------------------------------------------------------------------------
class GrizzlyBot:
    def __init__(self, config: Config):
        self.config = config
        self.grizzly = GrizzlyClient(
            config.grizzly_api_key, config.grizzly_api_url, config.request_timeout
        )
        self.bot = Bot(command_prefix=config.command_prefix,
                       intents=Intents.default() | Intents.MESSAGE_CONTENT)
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
                await ctx.send("🛑 Stopping active number requests.")
                return
            # !grizzly <service> [<country>] [<max_price>]
            service = tokens[1]
            country = tokens[2] if len(tokens) > 2 else ""
            max_price = tokens[3] if len(tokens) > 3 else ""
            if not service:
                await ctx.send("Specify a service: `!grizzly wx`")
                return
            await self._start_acquisition(ctx, service, country, max_price)

    @staticmethod
    def help_text() -> str:
        return (
            "**Grizzly SMS Commands**\n"
            "- `!grizzly <service>` — request a number (e.g. `wx`)\n"
            "- `!grizzly <service> <country>` — request for a specific country\n"
            "- `!grizzly <service> <country> <max_price>` — cap the price (e.g. `2.0`)\n"
            "- `!grizzly help` — show this help\n\n"
            "Example: `!grizzly wx 62 2.0`"
        )

    async def _start_acquisition(self, ctx, service: str, country: str,
                                 max_price: str) -> None:
        self.grizzly.set_target(
            service, country, max_price or self.config.max_price_default
        )

        await ctx.send(
            f"🔄 Requesting number for `{service}`"
            + (f" (country {country}, max {max_price})" if country or max_price else "")
            + f" — @{ctx.author.username}"
        )

        acquisition = await acquire(self.grizzly, self.config, cap=120.0)
        if acquisition.error is None:
            await ctx.send(
                f"✅ **Number acquired**\n"
                f"Service: `{acquisition.service}`\n"
                f"Activation: `{acquisition.activation_id}`\n"
                f"Phone: `{acquisition.phone_number}`\n"
                f"(polled {acquisition.poll_count} time(s))"
            )
        else:
            await ctx.send(f"❌ Could not acquire number: {acquisition.error}")

    def run(self) -> None:
        logging.basicConfig(
            level=os.environ.get("LOG_LEVEL", "INFO"),
            format="%(asctime)s | %(levelname)s | %(threadName)s | %(message)s",
        )
        LOG.info("starting: default country=%s price=%s",
                 self.config.default_country, self.config.max_price_default)

        def shutdown(_sig, _frame) -> None:
            LOG.info("shutdown requested")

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
        cfg = Config.from_env()
    except (ValueError, OSError) as exc:
        LOG.error("startup failed: %s", exc)
        return 2

    GrizzlyBot(cfg).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
