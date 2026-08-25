"""
Grizzly SMS Fluxer Bot
=======================

A [Fluxer](https://fluxer.app) bot (built on the `fluxerpy3` library — the
function/decorator-based successor to discord.py) that polls the
[Grizzly SMS](https://grizzlysms.com) API for virtual phone numbers and
delivers them into a Fluxer channel.

Workflow
--------
1. Connect to the Fluxer gateway with ``fluxerpy3.GatewayClient``.
2. Listen for ``!grizzly`` style commands on a text channel.
3. On ``!grizzly <service>`` (optionally ``<country> <max_price>``), open a
   Grizzly SMS "number request" and poll ``getNumber`` until Grizzly returns a
   real phone number (``ACCESS_NUMBER:<activation_id>:<phone_number>``).
4. Post the acquired number back into the Fluxer channel.

This mirrors the reference Grizzly SMS stock bot
(https://github.com/ErwannCharlier/GrizzlySmsBot) but adds a live Fluxer
front-end instead of an ntfy webhook.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from dataclasses import dataclass, field

import requests
from requests.adapters import HTTPAdapter

import fluxerpy3
from fluxerpy3 import Intents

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
    grizzly_prefix: str
    grizzly_api_url: str
    poll_interval: float
    request_timeout: float
    max_request_interval: float
    workers: int
    default_country: str = ""
    max_price_default: str = "999"

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            grizzly_api_key=_env_required("GRIZZLY_API_KEY"),
            fluxer_token=_env_required("FLUXER_TOKEN"),
            fluxer_channel_id=_env_required("FLUXER_CHANNEL_ID"),
            grizzly_prefix=_env_required("GRIZZLY_PREFIX"),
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

    def set_target(self, service: str, country: str, max_price: str,
                   provider_ids: str | None = None) -> None:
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
    def parse(body: str) -> tuple[str, str] | None:
        """Return ``(activation_id, phone_number)`` or ``None``."""
        parts = body.split(":", 2)
        if len(parts) == 3 and parts[0] == "ACCESS_NUMBER" and all(parts[1:]):
            return parts[1], parts[2]
        return None

    def close(self) -> None:
        self.session.close()


# ---------------------------------------------------------------------------
# Number acquisition (threaded poller)
# ---------------------------------------------------------------------------
@dataclass
class Acquisition:
    activation_id: str
    phone_number: str
    poll_count: int = 0
    error: str | None = None


class Acquirer(threading.Thread):
    """Polls Grizzly in a background thread until a number is acquired."""

    def __init__(self, grizzly: GrizzlyClient, config: Config):
        super().__init__(name="grizzly-acquirer", daemon=True)
        self.grizzly = grizzly
        self.config = config
        self._stop = threading.Event()
        self._result: Acquisition | None = None
        self.poll_count = 0
        self.error: str | None = None

    def run(self) -> None:
        sleep_time = self.config.poll_interval
        while not self._stop.is_set() and self._result is None:
            try:
                body = self.grizzly.fetch()
                self.poll_count += 1
                parsed = GrizzlyClient.parse(body)
                if parsed:
                    self._result = Acquisition(*parsed, poll_count=self.poll_count)
                    LOG.info("acquired activation=%s number=%s (polls=%d)",
                             parsed[0], parsed[1], self.poll_count)
                    return
                if body == "NO_NUMBERS":
                    self.error = "no numbers available"
                else:
                    self.error = f"unexpected: {body[:120]}"
            except requests.HTTPError as e:
                self.error = f"HTTP {e.response.status_code}"
                self._stop.wait(min(self.config.max_request_interval, 3))
            except requests.RequestException as e:
                self.error = str(e)
                self._stop.wait(2)
            else:
                # Back off a little between polls so we don't hammer the API.
                self._stop.wait(sleep_time)
        # If the loop exited without a result, it was stopped.

    @property
    def result(self) -> Acquisition | None:
        return self._result

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------------------
# Fluxer bot
# ---------------------------------------------------------------------------
@dataclass
class BotState:
    config: Config
    grizzly: GrizzlyClient
    help_text: str = field(default_factory=lambda: """
**Grizzly SMS Commands**
- `!grizzly <service>` — request a number for a service (e.g. `wx`)
- `!grizzly <service> <country>` — request for a specific country code
- `!grizzly <service> <country> <max_price>` — cap the price (e.g. `2.0`)
- `!grizzly help` — show this help

Example: `!grizzly wx 62 2.0`""").strip()


class GrizzlyBot:
    def __init__(self, config: Config):
        self.config = config
        self.grizzly = GrizzlyClient(
            config.grizzly_api_key, config.grizzly_api_url, config.request_timeout
        )
        self.state = BotState(config=config, grizzly=self.grizzly)
        self._acquirers: set[Acquirer] = set()

    # -- Fluxer gateway handlers -----------------------------------------
    def _on_ready(self, data: dict) -> None:
        user = data.get("user", {})
        LOG.info("[READY] logged in as %s (id=%s)",
                 user.get("username"), user.get("id"))

    def _on_message_create(self, data: dict) -> None:
        content = data.get("content", "")
        author = data.get("author", {}) or {}
        if author.get("bot"):
            return

        prefix = self.config.grizzly_prefix
        if not content.startswith(prefix):
            return

        channel_id = data.get("channel_id", "")
        if not channel_id:
            return

        rest = fluxerpy3.Client(token=self.config.fluxer_token)
        try:
            self._handle_command(rest, channel_id, content, author)
        except Exception as exc:  # surface errors into the channel
            LOG.exception("command handling failed")
            try:
                rest.send_message(channel_id, f"⚠️ Grizzly error: {exc}")
            except Exception:
                pass
        finally:
            try:
                rest.http.close()
            except Exception:
                pass

    def _handle_command(self, rest: fluxerpy3.Client, channel_id: str,
                        content: str, author: dict) -> None:
        parts = content[len(self.config.grizzly_prefix):].split()
        if not parts:
            rest.send_message(channel_id, self.state.help_text)
            return

        sub = parts[0].lower()
        if sub in ("help", "?"):
            rest.send_message(channel_id, self.state.help_text)
            return
        if sub == "stop":
            self._stop_all()
            rest.send_message(channel_id, "🛑 Stopping active number requests.")
            return

        # `!grizzly <service> <country> <max_price>`
        service = parts[1]
        country = parts[2] if len(parts) > 2 else ""
        max_price = parts[3] if len(parts) > 3 else ""

        if not service:
            rest.send_message(channel_id, "Specify a service: `!grizzly wx`")
            return

        self._start_acquisition(rest, channel_id, service, country, max_price,
                                author.get("username", "anon"))

    def _start_acquisition(self, rest: fluxerpy3.Client, channel_id: str,
                           service: str, country: str, max_price: str,
                           requester: str) -> None:
        if country:
            self.grizzly.set_target(service, country,
                                    max_price or self.config.max_price_default)
        else:
            self.grizzly.set_target(service, "",
                                    max_price or self.config.max_price_default)

        rest.send_message(channel_id,
                          f"🔄 Requesting number for `{service}`"
                          + (f" (country {country}, max {max_price})"
                             if country or max_price else "")
                          + f" — @{requester}")

        acquirer = Acquirer(self.grizzly, self.config)
        self._acquirers.add(acquirer)
        acquirer.start()
        # Poll for the result on the event loop so we can reply promptly.
        self._wait_and_report(rest, channel_id, acquirer)

    def _wait_and_report(self, rest: fluxerpy3.Client, channel_id: str,
                         acquirer: Acquirer) -> None:
        # Block this coroutine until the thread finishes (max ~2 min cap).
        acquirer.join(timeout=120.0)
        self._acquirers.discard(acquirer)

        if acquirer.result is not None:
            rest.send_message(
                channel_id,
                f"✅ **Number acquired**\n"
                f"Service: `{acquirer.result.service}`\n"
                f"Activation: `{acquirer.result.activation_id}`\n"
                f"Phone: `{acquirer.result.phone_number}`\n"
                f"(polled {acquirer.result.poll_count} time(s))",
            )
        else:
            reason = acquirer.error or "stopped/timeout"
            rest.send_message(channel_id, f"❌ Could not acquire number: {reason}")

    def _stop_all(self) -> None:
        for a in list(self._acquirers):
            a.stop()

    # -- Lifecycle --------------------------------------------------------
    def run(self) -> None:
        logging.basicConfig(
            level=os.environ.get("LOG_LEVEL", "INFO"),
            format="%(asctime)s | %(levelname)s | %(threadName)s | %(message)s",
        )
        LOG.info("starting: service target default country=%s price=%s",
                 self.config.default_country, self.config.max_price_default)

        intents = Intents.DEFAULT | Intents.GUILD_MESSAGES
        gw = fluxerpy3.GatewayClient(
            token=self.config.fluxer_token,
            gateway_url="",
            intents=intents,
        )
        gw.on("READY", self._on_ready)
        gw.on("MESSAGE_CREATE", self._on_message_create)

        def shutdown(_sig, _frame):
            LOG.info("shutdown requested")
            self._stop_all()

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)

        try:
            LOG.info("connecting to gateway...")
            gw.connect()
        finally:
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

    bot = GrizzlyBot(cfg)
    bot.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
