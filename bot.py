"""
Grizzly SMS Fluxer Bot
=======================

A [Fluxer](https://fluxer.app) bot (built on [`fluxer-py`](https://pypi.org/project/fluxer-py/))
that talks to the **[Grizzly SMS](https://grizzlysms.com)** API: request virtual phone
numbers, relay the verification SMS, query balance, list services/countries/prices,
and top up via crypto.

The PyPI package name is ``fluxer-py`` but the *import* name is ``fluxer``::

    import fluxer
    from fluxer import Bot, Intents

This is a reimplementation of the upstream
(https://github.com/ErwannCharlier/GrizzlySmsBot): same Grizzly SMS activation
API, but with a live Fluxer front-end instead of an ntfy webhook.

API workflow
------------
1. Connect to the Fluxer gateway via ``fluxer.Bot`` (async).
2. Register ``!grizzly`` commands on a text channel.
3. ``!grizzly <service> [<country>] [<max_price>]`` requests a number for the
   **cheapest** serving country and polls ``getNumber`` until Grizzly returns a
   real phone number. ``<country>`` (a Grizzly numeric code) pins the country,
   and ``<max_price>`` caps what you pay.
4. Each active number runs on its own monitor thread: polls ``getStatusV2`` for
   a code/SMS, relays the result, and **auto-cancels** after
   ``sms_timeout_seconds`` (default 300 s) so the balance isn't wasted.
5. After acquisition (or cancel) the bot posts the account balance. If the
   balance is below the price cap the user is told to top up via ``!grizzly topup``.

Auth
----
By default the bot accepts requests from **everyone** in the channel. Set
``authenticated_account_ids`` (a JSON list) in ``config.json`` to require an
allowlist; admins manage it at runtime with ``!grizzly auth add/remove/list``.

Thread pool
-----------
Acquisition is a blocking HTTP loop. Each ``acquire()`` runs the loop on an
:class:`asyncio.to_thread` worker; a :class:`asyncio.Semaphore` caps concurrency
at ``THREADS``. Each request takes a slot; idle slots are free so you can fetch
as many numbers concurrently as your thread limit allows. A slot is released
once the request completes or is cancelled.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import fluxer
import requests
from fluxer import Bot, Intents

LOG = logging.getLogger("grizzly-fluxer")

# Seconds to wait for a reaction on a confirm-before-buy message before giving up.
CONFIRMATION_TIMEOUT_SECONDS = 60.0

# Seconds between edits of the live "requesting a number" watch message.
WATCH_EDIT_INTERVAL = 5


def _flag_emoji(country_code: str) -> str:
    """Turn a 2-letter country code into its flag emoji (🇺🇸).

    Region indicators are Unicode code points 0x1F1E6 + (letter - 'A'),
    so 'us' -> 🇺🇸. Returns empty for anything that isn't two ASCII letters,
    so a non-standard code never produces garbage.
    """
    code = (country_code or "").strip().upper()
    if len(code) != 2:
        return ""
    if not (65 <= ord(code[0]) <= 90 and 65 <= ord(code[1]) <= 90):
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in code)


def _country_name(code: str, name: str) -> str:
    """Render a country as "<flag> <name>" using the provided name, falling
    back to a title-cased code when the name is empty."""
    flag = _flag_emoji(code)
    label = name.strip() if name else (code[0:2].title() if len(code) >= 2 else code)
    return f"{flag} {label}".strip() if flag else label


def _coerce_price(value: str) -> Optional[float]:
    """Parse a price string into a float, returning ``None`` when it isn't one.

    Accepts bare floats (``"2.0"``) and comma-decimal strings (``"2,0"``),
    so a user typing their locale's decimal separator still works. Anything
    that isn't a number (a country code, a service name, garbage) returns
    ``None`` so the caller can decide how to treat it.
    """
    text = (value or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _classify_request(tokens: list[str]) -> tuple[str, Optional[str], Optional[str]]:
    """Split ``!grizzly <args>`` tokens into ``(service, pin_country, max_price)``.

    ``tokens[1]`` is the service name. Following tokens are read left to right:
    a bare integer is treated as a Grizzly numeric country code
    (``pin_country``), and a decimal number (``.`` or ``,``) as the optional
    price cap (``max_price``). Reading country before price matches the
    ``service country price`` argument order. The price is returned as the
    original token string so callers can both ``float()`` it and echo it back
    to the user.
    """
    service = tokens[1]
    pin_country: Optional[str] = None
    max_price: Optional[str] = None
    for tok in tokens[2:]:
        if tok.lstrip("-").isdigit():
            pin_country = tok
        elif _coerce_price(tok) is not None:
            max_price = tok
    return service, pin_country, max_price


# Config location: `config.json` sitting next to bot.py. In Docker the repo is
# mounted so config.json lands in /app beside bot.py (see docker-compose.yml).
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# Built-in defaults. Keys omitted from the config file fall back here, so a
# minimal config only needs the three required values.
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
    "acquisition_timeout_seconds": 120.0,
    "poll_interval": 1.0,
    "request_timeout_seconds": 10.0,
    "max_request_interval": 5.0,
    "log_level": "INFO",
    "sms_timeout_seconds": 300,
    # Fluxer self-hosting (Fluxcord-style). Empty = the public Fluxer network.
    # `fluxer_api_base_url` is resolved through `.well-known/fluxer` to find the
    # `api`/`media`/`webapp` endpoints; leave `fluxer_media_base_url` empty to
    # inherit the resolved `media` endpoint.
    # `admin_account_ids` / `authenticated_account_ids` are JSON lists of Fluxer
    # user ids for admin commands (`!grizzly admin`) and request access (empty =
    # everyone). `confirmation_required` gates each request behind a reaction.
    # `message_ttl_seconds` deletes bot-posted messages after N seconds (0 off).
    "fluxer_api_base_url": "",
    "fluxer_media_base_url": "",
    "admin_account_ids": [],
    "authenticated_account_ids": [],
    "confirmation_required": False,
    "message_ttl_seconds": 30,
}


def _normalize_api_base(base: str) -> str:
    """Ensure a Fluxer API base ends in ``/v1`` (fluxer.py appends paths)."""
    base = base.rstrip("/")
    return f"{base}/v1" if not base.endswith("/v1") else base


def _resolve_fluxer_endpoints(bootstrap: str) -> dict:
    """Discover Fluxer endpoints via ``.well-known/fluxer``.

    Fluxcord uses the same pattern: a base URL plus a
    ``.well-known/fluxer`` fetch returning the ``api`` / ``media`` (CDN) /
    ``webapp`` endpoints, so a deployment can point at a self-hosted Fluxer
    without hard-coding every URL.
    """
    bootstrap = bootstrap or "https://api.fluxer.app"
    defaults = {
        "api": _normalize_api_base(bootstrap),
        "media": "https://fluxerusercontent.com",
        "webapp": "https://fluxer.app",
    }
    url = f"{bootstrap.rstrip('/')}/.well-known/fluxer"
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        endpoints = resp.json().get("endpoints", {}) or {}
        return {
            "api": _normalize_api_base(
                endpoints.get("api") or f"{bootstrap.rstrip('/')}/v1"
            ),
            "media": endpoints.get("media") or defaults["media"],
            "webapp": endpoints.get("webapp") or defaults["webapp"],
        }
    except requests.RequestException as e:
        LOG.debug("Fluxer well-known discovery failed (%s); using defaults", e)
        return defaults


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
    acquisition_timeout_seconds: float = 120.0
    command_prefix: str = "!"
    command_name: str = "grizzly"
    default_country: str = ""
    max_price_default: str = "999"
    sms_timeout_seconds: float = 300.0
    log_level: str = "INFO"
    # Fluxer self-hosting knobs (mirroring Fluxcord's config pattern). When
    # empty, fluxer.py falls back to its own default (the public
    # https://api.fluxer.app/v1). These let the bot target a self-hosted or
    # regional Fluxer API instead.
    fluxer_api_base_url: str = ""
    fluxer_media_base_url: str = ""
    admin_account_ids: tuple[str, ...] = ()
    authenticated_account_ids: tuple[str, ...] = ()
    confirmation_required: bool = False
    # Seconds after a bot-posted message is sent before it is deleted to keep
    # the channel tidy. 0 disables automatic deletion.
    message_ttl_seconds: float = 30.0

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
                acquisition_timeout_seconds=float(merged["acquisition_timeout_seconds"]),
                sms_timeout_seconds=float(merged["sms_timeout_seconds"]),
                log_level=str(merged["log_level"]),
                fluxer_api_base_url=str(merged["fluxer_api_base_url"]).strip(),
                fluxer_media_base_url=str(merged["fluxer_media_base_url"]).strip(),
                admin_account_ids=tuple(
                    str(x).strip() for x in (merged["admin_account_ids"] or []) if x
                ),
                authenticated_account_ids=tuple(
                    str(x).strip() for x in (merged["authenticated_account_ids"] or []) if x
                ),
                confirmation_required=bool(merged["confirmation_required"]),
                message_ttl_seconds=float(merged["message_ttl_seconds"]),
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

    Endpoint is ``handler_api.php`` (GET); every action takes ``api_key`` plus
    action-specific params. Responses are ``KEY:VALUE`` text for
    ``getNumber``/``getStatus``/``getStatusV2``/``getBalance``/``setStatus`` and
    JSON for ``getPrices``/``getServicesList``/``getCountries``.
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

    def get_countries(self) -> dict:
        """Return the raw getCountries dict: {<code>: {id, eng}, ...}.

        One of the few endpoints returning a mapping keyed by country code
        rather than a JSON array.
        """
        res = self._get("getCountries")
        return res.get("json", {})

    # -- getPrices (service_country: price) --------------------------------
    def get_prices(self, service: str = "", country: str = "") -> dict:
        params = {}
        if service:
            params["service"] = service
        if country:
            params["country"] = country
        res = self._get("getPrices", params)
        return res.get("json", {})

    def cheapest_country(self, service: str, max_price: str = "",
                         pin_country: str = "") -> tuple[str, str, float] | None:
        """Cheapest country serving ``service`` within the optional ceiling.

        ``getPrices`` returns a **nested** mapping of
        ``{country: {service: {"cost": <price>, "count": <qty>}}}`` — not the
        flat ``service_country -> price`` map the bot once assumed. The old
        filter (``key.startswith(service + "_")``) matched neither the country
        key nor the nested shape, so it skipped every entry, always returned
        ``None``, and left the price cap (999) as the fallback.

        When ``pin_country`` is given (a Grizzly numeric country code) only
        that country is considered, ignoring the cheapest-selection logic.
        """
        prices = self.get_prices(service=service)
        if not prices:
            # getPrices can return nothing useful; fall back to the default
            # country so the request still goes through.
            LOG.debug("no prices returned for service %s", service)
            return None

        best: tuple[str, float] | None = None
        for country_code, services in prices.items():
            if not isinstance(services, dict):
                continue
            if pin_country and country_code != pin_country:
                continue
            entry = services.get(service)
            if entry is None:
                continue
            # ``cost`` is the numeric price; tolerate either a bare value or
            # the documented {"cost": ..., "count": ...} dict.
            cost_raw = entry.get("cost") if isinstance(entry, dict) else entry
            if cost_raw is None:
                continue
            try:
                price = float(cost_raw)
            except (TypeError, ValueError):
                continue
            if max_price and price > float(max_price):
                continue
            if best is None or price < best[1]:
                best = (country_code, price)

        if best is None:
            return None
        countries = self.get_countries()
        info = countries.get(best[0])
        name = info.get("eng") if isinstance(info, dict) else ""
        return (best[0], name, best[1])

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
        """Short status label from getStatus (e.g. ``STATUS_OK:54321``)."""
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
# Number acquisition + SMS monitoring (async, off the event loop)
# ---------------------------------------------------------------------------
@dataclass
class Acquisition:
    activation_id: str = ""
    phone_number: str = ""
    service: str = ""
    service_name: str = ""  # full Grizzly service name; "" when unknown
    country: str = ""
    poll_count: int = 0
    error: Optional[str] = None
    cost: float = 0.0
    # populated by the monitor
    code: Optional[str] = None
    sms: Optional[str] = None
    cancelled: bool = False


@dataclass
class _Browse:
    """Live browse session for one channel's services/countries listing.

    ``last_msg`` is the page currently shown (deleted before the next page);
    ``command_msg`` is the original command, deleted once its page is shown.
    """
    header: str
    total: int
    bodies: list[str]
    command_msg: object = None
    last_msg: object = None


async def _poll_loop(grizzly: GrizzlyClient, config: Config) -> Acquisition:
    """Poll Grizzly until a number is acquired or the outer timeout cancels us.

    ``NO_NUMBERS`` is transient: Grizzly keeps the request open and returns a
    number on a later poll, so we keep polling. The hard timeout is imposed by
    :func:`acquire` (``asyncio.wait_for``), which cancels this coroutine when
    ``timeout`` elapses.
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
                  timeout: float = 120.0) -> Acquisition:
    """Poll Grizzly until a number is acquired or the timeout elapses.

    Blocking HTTP runs via :func:`asyncio.to_thread` so the event loop stays
    responsive; ``asyncio.wait_for`` imposes the hard ``timeout`` and cancels
    the underlying poll coroutine on timeout.
    """
    try:
        return await asyncio.wait_for(_poll_loop(grizzly, config), timeout=timeout)
    except asyncio.TimeoutError:
        return Acquisition(error="timeout", service=grizzly.service,
                           country=grizzly.country)


async def _sms_monitor(grizzly: GrizzlyClient, config: Config,
                       activation_id: str, country: str, service: str,
                       phone_number: str) -> Acquisition:
    """Poll getStatusV2 for a code/SMS, auto-canceling on timeout.

    Grizzly drives an activation through status labels:
    ``STATUS_WAIT_CODE`` (code pending) -> ``STATUS_OK:<code>``. getStatusV2
    returns ``verification`` type, ``code``, and ``sms``. We wait up to
    ``sms_timeout_seconds`` for a code; if none arrives we cancel the
    activation so the number (and balance) aren't wasted, then return an
    ``Acquisition`` describing the outcome.
    """
    deadline = loop = None
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + config.sms_timeout_seconds
    except Exception:
        deadline = time.monotonic() + config.sms_timeout_seconds

    sleep_time = min(config.poll_interval, config.max_request_interval)
    polls = 0
    last_detail: dict = {}
    while True:
        try:
            detail = await asyncio.to_thread(grizzly.get_status_v2, activation_id)
            last_detail = detail.get("json", detail)
            polls += 1
            # getStatusV2 nests the payload under ``sms``::
            #     {"sms": {"dateTime": ..., "code": "...", "text": "..."}}.
            # Older / v1-style responses put code, sms and a verification
            # label at the top level, so fall back to those if `sms` absent.
            sms_obj = last_detail.get("sms")
            if isinstance(sms_obj, dict):
                code = sms_obj.get("code")
                sms_text = sms_obj.get("text", "")
            else:
                code = last_detail.get("code")
                sms_text = last_detail.get("sms", "")
            verification = last_detail.get("verification")
            if code:
                return Acquisition(activation_id, phone_number, service=service,
                                   country=country, code=str(code), sms=sms_text,
                                   poll_count=polls)
            # STATUS_WAIT_CODE / STATUS_OK-without-code: keep waiting.
            if verification and str(verification).upper().startswith("STATUS_OK"):
                # v2 sometimes codes the number under a non-`code` field.
                fallback = last_detail.get("sms")
                if isinstance(fallback, str) and fallback:
                    return Acquisition(activation_id, phone_number, service=service,
                                       country=country, code=str(fallback), sms=fallback,
                                       poll_count=polls)
            # check timeout
            now = loop.time() if loop is not None else time.monotonic()
            if now >= deadline:
                LOG.info("auto-cancelling activation %s after %ds", activation_id,
                         config.sms_timeout_seconds)
                try:
                    await asyncio.to_thread(grizzly.set_status, activation_id, "-1")
                except requests.RequestException as e:
                    LOG.warning("auto-cancel failed for %s: %s", activation_id, e)
                return Acquisition(activation_id, phone_number, service=service,
                                   country=country, cancelled=True, poll_count=polls,
                                   error="no_code_timeout")
        except requests.RequestException as e:
            LOG.warning("status poll %d failed: %s", polls, e)
        await asyncio.sleep(sleep_time)


class _WatchState:
    """Mutable state backing the live "requesting a number" watch message.

    The watch loop edits ONE message in place every
    :data:`WATCH_EDIT_INTERVAL` seconds, rendering the current status:
    waiting for a number (``request`` phase), the code (``code`` phase), or
    the final result (``done``). A countdown from the total expected wait
    keeps the user informed while acquisition/monitor run on worker threads.
    """

    def __init__(self, service: str, country: str, request_price: float,
                 country_name: str, acquisition_timeout: float,
                 sms_timeout: float):
        self.service = service
        self.country = country
        self.request_price = request_price
        self.country_name = country_name
        self.acquisition_timeout = acquisition_timeout
        self.sms_timeout = sms_timeout
        self.total_wait = acquisition_timeout + sms_timeout
        self.phase = "request"          # "request" | "code"
        self.phone_number = ""
        self.activation_id = ""
        self.code: Optional[str] = None
        self.sms: Optional[str] = None
        self.error: Optional[str] = None
        self.cancelled = False
        self.poll_count = 0
        self.done = False

    def text(self, start_time: float) -> str:
        """Render the message for the current phase (final text once ``done``)."""
        if self.done:
            return self.final_text()
        remaining = max(0, self.total_wait - (time.monotonic() - start_time))
        svc = self.service.replace("`", "\\`")
        if self.phase == "request":
            country = (f"\nCountry: {_country_name(self.country, self.country_name)}"
                       if self.country and self.country_name else "")
            return (
                f"🔄 Requesting number for `{svc}`{country}"
                + f"\n💰 Cost: `{self.request_price:.2f}`"
                + "\n📌 Cancel anytime with `!g stop`"
                + f"\n⏳ Waiting for a number… ({remaining:.0f}s left, "
                  f"poll {self.poll_count})"
            )
        # phase == "code": the number has been acquired, waiting for the code.
        return (
            f"📱 Number acquired: `{self.phone_number.replace(chr(96), chr(92)+chr(96))}`"
            + f"\nService: `{svc}`"
            + f"\nCountry: {_country_name(self.country, self.country_name)}"
            + "\n📨 Code: waiting…"
            + f"\n💰 Cost: `{self.request_price:.2f}`"
            + "\n📌 Cancel anytime with `!g stop`"
            + f"\n⏳ Waiting for the code… ({remaining:.0f}s left, "
              f"polled {self.poll_count} time(s))"
        )

    def final_text(self) -> str:
        """Render the finished message: the number, code, or outcome."""
        svc = self.service.replace("`", "\\`")
        if self.error:
            body = f"❌ Could not acquire a number for `{svc}`"
            if self.error:
                body += f": {self.error}"
            if self.country and self.country_name:
                body += f"\nCountry: {_country_name(self.country, self.country_name)}"
            return body
        # An activation was created: show the phone, then the code/outcome.
        body = (
            f"📱 Number: `{self.phone_number.replace(chr(96), chr(92)+chr(96))}`"
            + f"\nService: `{svc}`"
        )
        if self.activation_id:
            body += f"\nID: `{self.activation_id}`"
        if self.code is not None:
            body += f"\n🔢 Code: `{self.code.replace(chr(96), chr(92)+chr(96))}`"
        elif self.cancelled:
            body += (f"\n❌ Timed out — no code within "
                     f"{self.sms_timeout:.0f}s — auto-cancelled to save balance.")
        else:
            body += ("\n❓ No code received (activation still valid). Run "
                     "`!grizzly status2 <id>` to check it later.")
        body += f"\n💰 Cost: `{self.request_price:.2f}`"
        if self.sms:
            body += f"\n📨 SMS: `{self.sms.replace(chr(96), chr(92)+chr(96))}"
        return body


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
        # Fluxer API base. Empty -> fluxer.py uses its own default (public
        # Fluxer network). When `fluxer_api_base_url` is set, `from_file` has
        # already run `.well-known/fluxer` discovery so `fluxer_api_base_url`
        # points at the resolved API endpoint.
        self.fluxer_endpoints = _resolve_fluxer_endpoints(config.fluxer_api_base_url)
        api_url = (
            self.fluxer_endpoints["api"]
            if self.fluxer_endpoints["api"]
            else None
        )
        self.bot = Bot(command_prefix=config.command_prefix,
                       intents=Intents.default() | Intents.MESSAGE_CONTENT,
                       api_url=api_url)
        # Message expiry: every bot-posted message is scheduled for deletion
        # after `message_ttl_seconds`. All sends funnel through two fluxer
        # boundaries -- `Message.send` (ctx.send replies) and `Channel.send`
        # (from `_safe_post`, the confirm prompt, and browse/page-turning) --
        # so we wrap those once here to cover every message without editing
        # each call site.
        self._channel_send_raw: Optional[Callable] = None
        self._patch_send_expiry()
        # Bounded pool: at most ``workers`` acquisitions running at once; each
        # running slot is one active number request.
        self._sem = asyncio.Semaphore(config.workers)
        self._stop_requested = False
        # Live admin set (base list from config; runtime edits mutate this,
        # not the frozen Config).
        self.admin_ids = set(config.admin_account_ids)
        # Live authenticated set (users allowed to use the bot). Empty =
        # everyone; runtime edits mutate this, not the frozen Config.
        self.authenticated_ids = set(config.authenticated_account_ids)
        # Active number requests: activation id -> Acquisition. Tracks every
        # number being polled so `stop` can cancel and report each one.
        # Monitors update their entry from their own thread; the loop stops
        # them from the main thread, hence the lock.
        self._active: dict[str, Acquisition] = {}
        self._active_lock = threading.Lock()
        # Pending confirmations: message_id -> (asyncio.Event, result_holder).
        # The command awaits the event; on_raw_reaction_add sets the result
        # (✅ -> proceed, ❌ -> cancel) and fires it.
        self._pending: dict[int, tuple[asyncio.Event, list]] = {}
        self._pending_lock = threading.Lock()
        # Browse sessions: channel_id -> _Browse. One active listing per
        # channel; a bare number in the channel advances it.
        self._browse: dict[str, _Browse] = {}
        # Messages we've posted that are eligible for deletion (everything the
        # bot sends except the live watch message, which is posted through the
        # raw, un-TTL'd send). Purged on each new command and via the per-message
        # TTL, so a channel never accumulates stale responses while a new
        # request is underway.
        self._tracked_messages: list[object] = []
        self._tracked_lock = threading.Lock()
        # Live watch messages (posted raw so they survive the TTL and can be
        # edited in place while their request is running). Once a request
        # finishes they move to `_tracked_messages` so a later command can purge
        # them; otherwise an untracked raw message would linger in the channel.
        self._live_watches: list[object] = []
        self._register(config.command_name)

    # -- tracked/collection helpers ---------------------------------------
    def _drop_tracked(self, message) -> None:
        """Remove `message` from `_tracked_messages`, no-op if already purged.

        `_purge_responses` clears `_tracked_messages` before deleting, so a
        later `remove()` (from the TTL task or `_safe_delete`) would raise
        `ValueError` on the empty list and abort its loop. This makes removal
        safe regardless of ordering.
        """
        with self._tracked_lock:
            if message in self._tracked_messages:
                self._tracked_messages.remove(message)

    def _drop_live_watch(self, watch_msg) -> None:
        """Remove `watch_msg` from `_live_watches`, no-op if already purged."""
        with self._tracked_lock:
            if watch_msg in self._live_watches:
                self._live_watches.remove(watch_msg)

    # -- message expiry ----------------------------------------------------
    def _patch_send_expiry(self) -> None:
        """Wrap the two fluxer send boundaries to auto-delete bot messages.

        Every bot message goes through exactly one of two ``fluxer`` methods:
        :meth:`Message.send` (what ``ctx.send(...)`` and ``command_msg.send``
        invoke) or :meth:`Channel.send` (channels fetched by
        ``fetch_channel`` / ``_get_channel`` and used by ``_safe_post``, the
        confirm prompt, and browse/page-turning). Wrapping both means every
        bot message is scheduled for deletion after ``message_ttl_seconds``
        without editing a single call site.

        The original coroutine is kept and awaited so behaviour is identical;
        we add a scheduled deletion task (sleep-then-await) and swallow the
        resulting ``NotFound`` once the message has gone.
        """
        import fluxer.models.channel
        import fluxer.models.message

        ttl = self.config.message_ttl_seconds
        self._ttl_enabled = ttl > 0
        self._schedule_delete = None
        if not self._ttl_enabled:
            return
        LOG.info("message expiry enabled: bot messages auto-delete after %.0fs", ttl)

        def _schedule_delete(msg, loop) -> None:
            """Delete ``msg`` after ``ttl`` seconds on the running loop.

            ``fluxer``'s ``Message.delete`` is a coroutine, so it must be
            awaited. A plain ``loop.call_later(ttl, msg.delete)`` would fire an
            un-awaited coroutine and delete nothing — the exact reason the 30s
            TTL silently never fired. Schedule a small task that sleeps then
            awaits the delete.
            """
            async def _delayed_delete() -> None:
                if msg is None:
                    return
                try:
                    await asyncio.sleep(ttl)
                    await msg.delete()
                except Exception:  # noqa: BLE001 — already gone (purged by a
                    pass            # command or the user); nothing left to delete
                finally:
                    self._drop_tracked(msg)
            try:
                loop.create_task(_delayed_delete())
            except RuntimeError:
                pass

        self._schedule_delete = _schedule_delete

        async def _sent_delete(original, *args, **kwargs):
            msg = await original(*args, **kwargs)
            with self._tracked_lock:
                self._tracked_messages.append(msg)
            if self._schedule_delete is not None:
                self._schedule_delete(msg, asyncio.get_event_loop())
            return msg

        # Wrap Channel.send (covers fetch_channel().send / _get_channel().send).
        def _wrap_channel(cls):
            original_send = cls.send
            # Keep a TTL-free reference before wrapping it: the live "watch"
            # message is edited in place for a while, so it must not be
            # auto-deleted at `message_ttl_seconds`.
            if self._channel_send_raw is None:
                self._channel_send_raw = original_send
            async def send(self, *args, **kwargs):
                return await _sent_delete(original_send, self, *args, **kwargs)

            cls.send = send
            return original_send

        def _wrap_message(cls):
            original_send = cls.send

            async def send(self, *args, **kwargs):
                return await _sent_delete(original_send, self, *args, **kwargs)

            cls.send = send

        _wrap_channel(fluxer.models.channel.Channel)
        _wrap_message(fluxer.models.message.Message)

    # -- auth helpers ------------------------------------------------------
    def _is_admin(self, ctx) -> bool:
        """True if the caller's Fluxer account id is in the admin list."""
        account_id = str(getattr(ctx.author, "id", ""))
        return account_id in self.admin_ids

    def _is_authenticated(self, ctx) -> bool:
        """True if the caller's id is allowed (empty allowlist = everyone)."""
        if not self.authenticated_ids:
            return True
        account_id = str(getattr(ctx.author, "id", ""))
        return account_id in self.authenticated_ids

    async def _require_admin(self, ctx) -> bool:
        """Guard for admin commands; replies and returns False if not admin."""
        if not self._is_admin(ctx):
            await ctx.send("🚫 Admins only.")
            return False
        return True

    async def _require_authenticated(self, ctx, service: str) -> bool:
        """Guard for number requests; replies and returns False if denied."""
        if self._is_authenticated(ctx):
            return True
        if self.authenticated_ids:
            await ctx.send("🔒 This bot is invite-only. Ask an admin to `!grizzly auth add <your_id>`.")
        else:
            await ctx.send(f"⚠️ Number requests are currently locked. Ask an admin to `!grizzly auth add <your_id>`.")
        return False

    # -- registration / dispatch ------------------------------------------
    def _register(self, command_name: str) -> None:
        @self.bot.command(command_name)
        async def grizzly(ctx) -> None:
            # ctx is a Message; ctx.content is the full "!grizzly ..." text.
            tokens = ctx.content.split()
            # Clear any stale bot responses before this command runs: every
            # bot message except the live watch message (while a request is
            # live) is eligible for deletion, so a channel never keeps an old
            # response around while a new request starts. Incoming messages
            # (Grizzly number/SMS responses) are *not* purged here — only
            # `!g stop` and the per-message TTL remove them. Then the user's
            # command message is deleted. (A 30s auto-delete also runs per
            # message; this just does it immediately on the next command.)
            await self._purge_responses(ctx)
            if len(tokens) < 2:  # bare prefix/command with no args
                await ctx.send(self.help_text())
                return
            # tokens[1] is either a subcommand (help/stop) or the service name.
            sub = tokens[1].lower()
            if sub in ("help", "?"):
                await ctx.send(self.help_text())
                return
            if sub == "stop":
                await self._cmd_stop(ctx)
                return
            if sub == "balance":
                await self._cmd_balance(ctx)
                return
            if sub == "services":
                await self._cmd_services(ctx, tokens[2:])
                return
            if sub == "countries":
                await self._cmd_countries(ctx, tokens[2:])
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
            if sub == "auth":
                await self._cmd_auth(ctx, tokens[2:])
                return
            if sub == "admin":
                await self._cmd_admin(ctx, tokens[2:])
                return
            # !grizzly <service> [<country>] [<max_price>]
            service, pin_country, max_price = _classify_request(tokens)
            await self._start_acquisition(ctx, service, max_price, pin_country)

        # `!g` is a short alias for `!grizzly`. It points at the exact same
        # handler above (the `g...` getServicesList/statusV2 lookups elsewhere
        # live on the client, not here, so no shadowing).
        @self.bot.command("g")
        async def _g_alias(ctx) -> None:
            return await grizzly(ctx)

        # Bare-number page turning: once a `!grizzly services`/`countries`
        # listing is browsing a channel, a bare-number message advances it
        # (deleting the old page + the number message). Registered as a
        # first-class event so it survives even when the command dispatcher
        # above has already handled (or ignored) the message.
        @self.bot.event
        async def on_message(message) -> None:
            content = (getattr(message, "content", "") or "").strip()
            if not content.isdigit():
                return
            # Ignore messages we didn't originate.
            try:
                if getattr(message.author, "bot", False):
                    return
            except Exception:  # noqa: BLE001
                return
            try:
                number = int(content)
            except ValueError:
                return
            await self._handle_page_turn(message, number)

        # Confirm-before-buy gate. When enabled, `_confirmation` posts a
        # message with ✅ / ❌ reactions and awaits this handler to learn
        # whether the user proceeded or cancelled. Without this registration
        # the confirmation always times out at `CONFIRMATION_TIMEOUT_SECONDS`
        # and fails open, turning the "confirm" into a 60s delay.
        @self.bot.event
        async def on_raw_reaction_add(raw) -> None:
            try:
                pending = self._pending.get(int(raw.message_id))
            except (AttributeError, TypeError, ValueError):
                return
            if pending is None:
                return
            if getattr(raw, "event_type", "") != "REACTION_ADD":
                return
            try:
                emoji = raw.emoji
                key = getattr(emoji, "unicode", None) or getattr(emoji, "name", None)
            except AttributeError:
                return
            result_holder = pending[1]
            if key == "\u2705":
                result_holder[0] = True
            elif key == "\u274c":
                result_holder[0] = False
            else:
                return
            ev = pending[0]
            with self._pending_lock:
                # Guard against a late reaction after the timeout: if the
                # message was already popped, this is a stale event.
                if self._pending.get(int(raw.message_id)) is not pending:
                    return
                ev.set()

    # -- static help -------------------------------------------------------
    @staticmethod
    def help_text() -> str:
        return (
            "**Grizzly SMS Commands**\n"
            "- `!grizzly <service>` - request a number (cheapest country)\n"
            "- `!grizzly <service> <max_price>` - cap the price (e.g. `2.0`)\n"
            "- `!grizzly <service> <country> [<max_price>]` - pin a country code (Grizzly numeric code) and optionally cap the price, e.g. `18 2.0`\n"
            "- `!grizzly status2 <activation_id>` - fetch full SMS + code (JSON v2)\n"
            "- `!grizzly status <activation_id>` - fetch activation status\n"
            "- `!grizzly setstatus <id> <status>` - -1 cancel, 1 ready, 3 wait-code,\n"
            "  6 complete, 8 cancel\n"
            "- `!grizzly balance` - show account balance\n"
            "- `!grizzly services [page|<letter>]` - list services (paginate or filter by first letter)\n"
            "- `!grizzly countries [page|<letter>]` - list countries (paginate or filter by first letter)\n"
            "  (saves the command; type a page number to jump pages, or a letter to filter)\n"
            "- `!grizzly prices [<service> [<country>]]` - show prices by country\n"
            "- `!grizzly topup` - show a USDT (Tron) top-up address\n"
            "- `!grizzly auth add <id>` / `remove <id>` / `list` - (admin) manage access\n"
            "- `!grizzly admin list` / `add` / `remove` - (admin) manage admin ids\n"
            "- `!grizzly stop` - cancel active number requests\n"
            "- `!g` - alias for `!grizzly`\n"
            ""
            "Example: `!grizzly wx 2.0` or `!grizzly wx 18 2.0` (country 18)\n"
        )

    # -- acquisition -------------------------------------------------------
    async def _start_acquisition(self, ctx, service: str,
                                 max_price: str, pin_country: str = "") -> None:
        cap = float(max_price or self.config.max_price_default)

        # Access gate.
        if not self._require_authenticated(ctx, service):
            return

        # Reject unknown services up front rather than letting the price lookup
        # return nothing (cheapest == None), which would fall back to the
        # default country and poll getNumber until the acquisition timeout.
        try:
            services = await asyncio.to_thread(self.grizzly.get_services)
        except requests.RequestException as e:
            self._sem.release()
            await ctx.send(f"❌ services lookup failed: {e}")
            return
        known = {str(s.get("code")).lower() for s in services if s.get("code")}
        if service.lower() not in known:
            self._sem.release()
            await ctx.send(f"❌ Unknown service `{service}`. Run `!grizzly services` to see the list.")
            return

        # Take a pool slot; if the bot is stopped, bail out.
        if self._stop_requested:
            await ctx.send("⏹️ Bot is stopping — request not started.")
            return
        await self._sem.acquire()
        if self._stop_requested:
            self._sem.release()
            await ctx.send("⏹️ Bot is stopping — request not started.")
            return

        # Country selection. When the user pinned a country code we must serve
        # it within the cap or bail — no silent fall-back to the default
        # country (that would send a request the user didn't ask for and waste
        # a slot on a number they never wanted). Otherwise pick the cheapest
        # country within the cap, falling back to the default country if prices
        # are unavailable or nothing is in range.
        #
        # `request_price` is the maxPrice actually sent to Grizzly; `gate_price`
        # is the balance threshold. Kept separate: when no price is known we
        # must not send maxPrice=0 (Grizzly returns nothing -> acquisition just
        # times out), yet the gate must not use the cap as a ceiling either
        # (comparing against 999 would reject every request the API accepts).
        # The default-country request carries no maxPrice, so Grizzly returns
        # the service's real list price.
        target = self.config.default_country
        request_price = cap
        gate_price = cap if max_price else 0.0
        cheapest = None
        if pin_country:
            try:
                cheapest = await asyncio.to_thread(
                    self.grizzly.cheapest_country, service,
                    "" if not max_price else str(cap), pin_country
                )
            except requests.RequestException as e:
                self._sem.release()
                await ctx.send(f"❌ price lookup failed: {e}")
                return
            if not cheapest:
                self._sem.release()
                await ctx.send(
                    f"❌ {service} isn't available in country {pin_country} "
                    f"for under {cap:.2f}. Try a different service or cap."
                )
                return
            target, _name, price = cheapest
            request_price = min(cap, price)
            gate_price = request_price
            LOG.info("pinned %s: country=%s price=%.2f (cap %.2f)",
                     service, target, price, gate_price)
        else:
            try:
                cheapest = await asyncio.to_thread(
                    self.grizzly.cheapest_country, service,
                    "" if not max_price else str(cap)
                )
            except requests.RequestException as e:
                self._sem.release()
                await ctx.send(f"❌ price lookup failed: {e}")
                return
            if cheapest:
                target, _name, price = cheapest
                # Cap is the max the user will pay; the country's list price is
                # the min we must allow. maxPrice = min(cap, price) keeps the
                # request inside the user's budget while allowing the chosen
                # country.
                request_price = min(cap, price)
                # The user is never charged more than this country's list price,
                # so that becomes the balance threshold.
                gate_price = request_price
                LOG.info("cheapest %s: country=%s price=%.2f (cap %.2f)",
                         service, target, price, gate_price)

        self.grizzly.set_target(service, target, str(request_price))

        # Balance gate: if we cannot even cover the threshold, tell the user to
        # top up and show the address. No auto-retry — they re-run later.
        try:
            balance = await asyncio.to_thread(self.grizzly.get_balance_float)
        except requests.RequestException as e:
            self._sem.release()
            await ctx.send(f"❌ balance check failed: {e}")
            return

        if balance < gate_price:
            self._sem.release()
            await ctx.send(
                f"⚠️ Balance is `{balance:.2f}`, the requested price cap is "
                f"`{gate_price:.2f}` — not enough to request a number right now."
            )
            await self._cmd_topup(ctx)
            return

        # The slot is already held (acquired above). Both awaits below are the
        # only *unguarded* ones between acquire() and the release in the finally
        # at line ~1323: if either raises, the exception currently escapes this
        # method WITHOUT releasing the slot, leaking it. Two leaks exhaust the
        # worker pool and every future request blocks forever on acquire() —
        # the "message deleted, no output" failure mode. Wrap this region so the
        # slot is always released before the exception propagates.
        try:
            await ctx.send(
                f"🔄 Requesting number for `{service}`"
                + (f" (max {max_price})" if max_price else "")
                + (f" → {_country_name(target, cheapest[1])}" if cheapest else "")
                + f" — @{ctx.author.username}"
            )

            # Optional confirm-before-buy. When enabled, ask the user to confirm
            # by reacting ✅ (proceed) or ❌ (cancel) before requesting the number.
            if self.config.confirmation_required:
                proceed = await self._confirmation(
                    "👉 Confirm purchase: request a " + service +
                    " number for " + ctx.author.username +
                    ((" (max " + max_price + ")") if max_price else "") +
                    " in " + _country_name(target, cheapest[1] if cheapest else "") +
                    " for up to " + f"{gate_price:.2f}" +
                    ". ✅ = buy, ❌ = cancel."
                )
                if not proceed:
                    # Cancel the slot (never requested a number).
                    self._sem.release()
                    await ctx.send("❌ Request cancelled — no number was requested.")
                    return
        except Exception as e:  # noqa: BLE001 -- release the slot, don't leak it.
            self._sem.release()
            LOG.warning("post/confirmation failed for %s: %s", service, e)
            await self._safe_post(f"⚠️ Could not start the request: {e}")
            return

        # Live "watch" message. The number IS requested (so `stop` can cancel
        # it and we pay for it); the old code just went silent for up to
        # acquisition_timeout + sms_timeout seconds, so the user never saw the
        # number or code until the end. Instead we post one message and edit it
        # in place every WATCH_EDIT_INTERVAL seconds, showing a live countdown
        # and how to cancel, then flipping to the phone number and finally code.
        watch = _WatchState(
            service=service,
            country=target,
            request_price=request_price,
            country_name=(cheapest[1] if cheapest else ""),
            acquisition_timeout=self.config.acquisition_timeout_seconds,
            sms_timeout=self.config.sms_timeout_seconds,
        )
        start_time = time.monotonic()
        watch_msg = None
        try:
            raw_channel_send = self._channel_send_raw
            channel = await self.bot.fetch_channel(self.config.fluxer_channel_id)
            if raw_channel_send is None:  # pragma: no cover - wrapper always runs
                raise RuntimeError("channel send handler not available")
            # TTL-free send: stays on screen for the whole acquisition + wait,
            # so it must not be auto-deleted at 30s.
            watch_msg = await raw_channel_send(
                channel, content=watch.text(start_time)
            )
            # Live and being edited in place: not eligible for deletion yet.
            # Record it so we can move it to `_tracked_messages` (or delete it)
            # once the request finishes.
            with self._tracked_lock:
                self._live_watches.append(watch_msg)
        except Exception as e:  # noqa: BLE001
            LOG.warning("watch message post failed: %s", e)

        async def _refresh_watch() -> None:
            if watch_msg is None:
                return
            try:
                while not watch.done:
                    await asyncio.sleep(WATCH_EDIT_INTERVAL)
                    await watch_msg.edit(content=watch.text(start_time))
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 -- message gone; stop editing.
                LOG.warning("watch refresh failed (message likely gone)")

        watch_task = asyncio.create_task(_refresh_watch())
        acquisition = None
        monitor = None
        try:
            acquisition = await acquire(
                self.grizzly, self.config,
                timeout=self.config.acquisition_timeout_seconds,
            )
            if acquisition.error is not None:
                watch.error = acquisition.error
                watch.done = True
            else:
                watch.phone_number = acquisition.phone_number
                watch.activation_id = acquisition.activation_id
                watch.phase = "code"
                # Register so `stop` knows about it (with cost) and track
                # until the monitor finishes.
                with self._active_lock:
                    self._active[acquisition.activation_id] = Acquisition(
                        acquisition.activation_id, acquisition.phone_number,
                        service=acquisition.service, country=acquisition.country,
                        cost=request_price,
                    )
                monitor = await _sms_monitor(
                    self.grizzly, self.config,
                    activation_id=acquisition.activation_id,
                    country=acquisition.country, service=acquisition.service,
                    phone_number=acquisition.phone_number,
                )
                # Paid for at `request_price`; carry it onto the monitor result
                # so feedback reports the real amount spent.
                monitor.cost = request_price
                watch.code = monitor.code
                watch.sms = monitor.sms
                watch.cancelled = monitor.cancelled
                watch.poll_count = monitor.poll_count
                watch.done = True
                # Drop registration now the number is done.
                with self._active_lock:
                    self._active.pop(acquisition.activation_id, None)
        except Exception as e:  # noqa: BLE001 -- report, don't crash the loop.
            LOG.warning("acquisition/monitor failed: %s", e)
            if not watch.error:
                watch.error = f"internal error: {e}"
            watch.done = True
        finally:
            # Release once: `stop` holds the slot for the number's lifetime,
            # so it must stay held until the monitor returns.
            self._sem.release()
            # The watch message is no longer being edited; drop it from the
            # live set and hand it to `_tracked_messages` so the next command's
            # purge deletes the completed result.
            with self._tracked_lock:
                self._drop_live_watch(watch_msg)
                if watch_msg is not None:
                    self._tracked_messages.append(watch_msg)
            # The watch was posted through the raw (un-wrapped) send, so it never
            # got a TTL. Schedule one now so a finished result also self-deletes
            # after `message_ttl_seconds` even if no new command purges it.
            if self._schedule_delete is not None:
                self._schedule_delete(watch_msg, asyncio.get_event_loop())
            if not watch_task.done():
                watch_task.cancel()
            try:
                await watch_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

        # Final edit to the result (or a plain post if the watch message
        # couldn't be posted at all), then report the balance (ephemeral).
        if watch_msg is not None:
            try:
                await watch_msg.edit(content=watch.text(start_time))
            except Exception:  # noqa: BLE001 -- message gone; nothing to do.
                pass
            await self._post_balance()
        elif acquisition is not None and acquisition.error is not None:
            await self._post_error(acquisition, request_price)
        elif monitor is not None:
            await self._post_number(monitor)


    # -- post-back helpers -------------------------------------------------
    async def _confirmation(self, prompt: str) -> bool:
        """Ask the user to confirm a purchase by reacting.

        Posts ``prompt`` to the channel, reacts it with ✅ / ❌, then awaits
        the user's reaction. Returns True on ✅ (proceed) or on timeout (lets
        the request continue so we never block the queue); False on ❌
        (cancel). The bot ignores its own reactions; the pending event is
        set/fired/cleared by ``on_raw_reaction_add``.
        """
        try:
            channel = await self.bot.fetch_channel(self.config.fluxer_channel_id)
            msg = await channel.send(content=prompt)
        except Exception as e:  # noqa: BLE001 — never crash the loop
            LOG.warning("confirmation post failed: %s", e)
            return True  # fail open: don't block the queue

        # Add the two reaction choices.
        try:
            await self.bot.add_reaction(msg.channel_id, msg.id, "✅")
            await self.bot.add_reaction(msg.channel_id, msg.id, "❌")
        except Exception as e:  # noqa: BLE001
            LOG.warning("add confirmation reactions failed: %s", e)

        # Await the user's reaction, bounded by a timeout. asyncio.Event (not
        # threading.Event) so awaiting never blocks the loop — the reaction
        # handler that sets it runs on the same loop.
        ev = asyncio.Event()
        result = [True]
        with self._pending_lock:
            self._pending[msg.id] = (ev, result)
        try:
            fired = await asyncio.wait_for(ev.wait(), timeout=CONFIRMATION_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            fired = False
        finally:
            with self._pending_lock:
                self._pending.pop(msg.id, None)

        if not fired:
            LOG.info("confirmation %s: timed out — continuing", msg.id)
            return True
        return result[0]

    async def _post_number(self, acquisition) -> None:
        if acquisition.cancelled:
            await self._safe_post(
                f"❌ **Timed out** for `{acquisition.service}` "
                f"(id `{acquisition.activation_id}`): no code within "
                f"{self.config.sms_timeout_seconds:.0f}s — auto-cancelled "
                f"to save balance. (cost `{acquisition.cost:.2f}`, polled {acquisition.poll_count} time(s))"
            )
        elif acquisition.code is not None:
            await self._safe_post(
                f"✅ **Code received**\\n"
                f"Service: `{acquisition.service.replace(chr(96), chr(92)+chr(96))}`\\n"
                f"Activation: `{acquisition.activation_id.replace(chr(96), chr(92)+chr(96))}`\\n"
                f"Phone: `{acquisition.phone_number.replace(chr(96), chr(92)+chr(96))}\\n"
                f"Code: `{acquisition.code.replace(chr(96), chr(92)+chr(96))}\\n"
                + (f"SMS: `{acquisition.sms.replace(chr(96), chr(92)+chr(96))}\\n" if acquisition.sms else "")
                + f"Cost: `{acquisition.cost:.2f}`, polled {acquisition.poll_count} time(s))"
            )
        else:
            await self._safe_post(
                f"❓ **No code** for `{acquisition.service}` "
                f"(id `{acquisition.activation_id}`), phone "
                f"`{acquisition.phone_number}` (polled {acquisition.poll_count} time(s))"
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

        The command's ctx is gone once a thread completes, so we post by
        channel ID: fetch the channel and call its ``send``.
        """
        try:
            channel = await self.bot.fetch_channel(self.config.fluxer_channel_id)
            await channel.send(content=text)
        except Exception as e:  # noqa: BLE001 — never crash the thread on a post
            LOG.warning("post to channel failed: %s", e)

    async def _safe_delete(self, message) -> None:
        """Delete a message, recovering from a closed bot connection.

        ``message`` may be a Message or a command ctx (both expose channel_id /
        id and a ``delete`` method). Logs and swallows failures so a stale
        reference never crashes the loop. Incoming messages (the Grizzly
        responses posted through the raw send) are not tracked, so we only
        discard them from the tracked set when they happen to be there.
        """
        try:
            await message.delete()
        except Exception:  # noqa: BLE001 — never crash the loop on a delete
            LOG.warning("delete failed")
        with self._tracked_lock:
            self._drop_tracked(message)

    async def _purge_responses(self, ctx) -> None:
        """Delete stale bot-posted responses and the triggering command.

        Deletes every *bot-posted* response currently in the channel — the
        ephemeral replies plus the watch message once a request is done. Any
        watch still live in `_live_watches` is a previous request's result that
        has gone stale (a new command supersedes it), so it is cancelled and
        removed here too — otherwise both the old and new watch stay on screen.
        Incoming messages (the actual Grizzly number/SMS responses, posted
        through the raw, un-TTL'd send) are **not** deleted here: only
        ``!g stop`` and the per-message TTL remove them, so a fresh command
        never discards a number that's still in use. Finally, the user's
        command message is deleted so the channel stays clean.
        """
        with self._tracked_lock:
            tracked = list(self._tracked_messages)
            self._tracked_messages.clear()
            live = list(self._live_watches)
            self._live_watches.clear()
        for msg in tracked:
            await self._safe_delete(msg)
        for watch in live:
            try:
                await watch.delete()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — already gone; nothing to do
                pass
        # Delete the triggering command itself.
        try:
            await self._safe_delete(ctx)
        except Exception:  # noqa: BLE001 — ctx already gone; ignore
            LOG.warning("delete command failed")

    async def _get_channel(self, channel_id) -> object:
        """Fetch (and cache) the channel object for the current listing."""
        if channel_id == str(self.config.fluxer_channel_id):
            return await self.bot.fetch_channel(self.config.fluxer_channel_id)
        try:
            return await self.bot.fetch_channel(channel_id)
        except Exception:  # noqa: BLE001
            LOG.warning("channel fetch failed for %s", channel_id)
            raise

    # -- stop --------------------------------------------------------------
    async def _cmd_stop(self, ctx) -> None:
        # Snapshot active numbers under the lock so we can cancel/report each
        # one, even if a monitor mutates the dict concurrently.
        with self._active_lock:
            active = dict(self._active)

        # Ask every active number to cancel itself (sets status -1 with the
        # cost already paid).
        cancelled_cost = 0.0
        report = []
        for activation_id, acq in active.items():
            try:
                await asyncio.to_thread(
                    self.grizzly.set_status, activation_id, "-1"
                )
                cancelled_cost += acq.cost
                report.append(
                    f"• `{acq.service}` ({acq.country}) id `{activation_id}` "
                    f"— paid `{acq.cost:.2f}`, cancelled"
                )
            except requests.RequestException as e:
                report.append(
                    f"• `{acq.service}` id `{activation_id}` — "
                    f"cancel failed: {e}"
                )
            self._active.pop(activation_id, None)

        # NOTE: intentionally do NOT set `self._stop_requested = True` here and
        # do NOT call `self.bot.close()`. `!g stop` must only cancel the active
        # numbers and leave the bot running, so new requests keep working. The
        # stop-flag + gateway-close shutdown is reserved for the signal handler
        # (SIGTERM/SIGINT), which is the only place that should actually tear
        # the process down.

        if not report:
            await ctx.send("✅ No active number requests to stop.")
        else:
            report.append(f"Total cancelled: `{len(report)} number(s)`, "
                         f"`{cancelled_cost:.2f}` spent")
            await ctx.send("🛑 Stopped active requests:\n" + "\n".join(report))

    # -- auxiliary commands ------------------------------------------------
    async def _cmd_balance(self, ctx) -> None:
        try:
            raw = await asyncio.to_thread(self.grizzly.get_balance)
        except requests.RequestException as e:
            await ctx.send(f"❌ balance request failed: {e}")
            return
        await ctx.send(f"💰 Balance: `{raw}`")

    @staticmethod
    def _classify_tokens(tokens: list[str]) -> tuple[str, str, int]:
        """Split command tokens into ``(filter, page)``.

        A trailing integer selects the page; a trailing alphabetic token
        selects a filter. The letter is lower-cased for the query but its
        original case is preserved (``filter_case``) so the header shows
        exactly what the user typed; non-alphanumeric tokens are ignored. With
        no letter present the listing shows the full set (pre-1.1 behaviour);
        with a letter present it filters to entries starting with that letter.
        """
        query = ""
        query_case = ""
        page = 1
        for tok in tokens:
            if tok.isdigit():
                try:
                    page = int(tok)
                except ValueError:
                    pass
            elif tok.isalpha():
                query = tok.lower()
                query_case = tok
            # non-alphanumeric tokens are ignored
        return query, query_case, page

    async def _cmd_services(self, ctx, args=None) -> None:
        """List services with text search and pagination.

        Usage:
            `!grizzly services`         page 1 of all services
            `!grizzly services 21`      page 21 of all services
            `!grizzly services E`       services starting with "e"
            `!grizzly services wx`      services starting with "w"
            `!grizzly services wx 3`    starting with "w" on page 3
            `<number>`                  after a listing, jump to that page

        ``args`` are the tokens after ``services``. A trailing integer is the
        page; a trailing letter is a first-letter filter (any case); otherwise
        any token is a free-text query. Shown one page at a time (default 1)
        with the command message removed; a following bare number advances.
        """
        args = args or []
        query, query_case, page = self._classify_tokens(args)
        if query:
            query = query.lower()

        try:
            services = await asyncio.to_thread(self.grizzly.get_services)
        except requests.RequestException as e:
            await ctx.send(f"❌ services request failed: {e}")
            return

        rows = [(str(s.get("code")), str(s.get("name") or "").strip())
                for s in services if s.get("code")]
        if query:
            rows = [r for r in rows if r[1].lower().startswith(query)]
        if not rows:
            await ctx.send("🔎 No services match that filter.")
            return

        header = f"📋 Services ({len(rows)})"
        if query:
            header = f"📋 Services — {query_case} ({len(rows)})"
        await self._start_browse(ctx, header, rows, page)

    async def _cmd_countries(self, ctx, args=None) -> None:
        """List countries with letter/first-code filtering and pagination.

        Usage:
            `!grizzly countries`        page 1 of all countries
            `!grizzly countries 21`     page 21 of all countries
            `!grizzly countries E`      country code/name starting with "e"
            `!grizzly countries e`      (case-insensitive; header shows "e")

        A trailing integer is the page; a trailing letter (any case) filters to
        entries whose code or name starts with that letter; otherwise the full
        set is listed, one page at a time (default page 1).
        """
        args = args or []
        query, query_case, page = self._classify_tokens(args)

        try:
            countries = await asyncio.to_thread(self.grizzly.get_countries)
        except requests.RequestException as e:
            await ctx.send(f"❌ countries request failed: {e}")
            return
        # getCountries returns a dict keyed by country code, e.g.
        # {"18":{"id":18,"eng":"Cameroon"}, ...} — not a JSON array.
        rows = [(str(code), str(info.get("eng", info.get("name", ""))).strip())
                for code, info in countries.items() if info]
        if query:
            # Filter on the full country name only (not the country code).
            rows = [r for r in rows if r[1].lower().startswith(query)]
        if not rows:
            await ctx.send("🔎 No countries match that filter.")
            return
        header = f"🌍 Countries ({len(rows)})"
        if query:
            header = f"🌍 Countries — {query_case} ({len(rows)})"
        await self._start_browse(ctx, header, rows, page)

    @staticmethod
    def _format_bodies(header, rows) -> list[str]:
        """Split ``(code, name)`` rows into Discord-sized page strings.

        Entries are laid out in a 3-column grid (three cells per line) so a
        listing of hundreds of services/countries stays short instead of one
        entry per line. Each cell is ``code name``; names are padded to a
        common width so the code/name columns line up evenly across every row.
        Each page stays under ~1990 chars: cells are packed greedily into rows
        of three and a page is flushed the instant the next row would overflow
        the budget, so every entry still appears.
        """
        if not rows:
            return [f"{header} (none)"]
        # Pad code and name to fixed widths so the columns line up evenly.
        code_w = max((len(code) for code, _ in rows), default=0)
        name_w = max((len(name) for _, name in rows), default=0)
        cell_w = code_w + 1 + name_w
        def cell(code, name):
            return f"{code:<{code_w}} {name:<{name_w}}"
        cells = [cell(code, name) for code, name in rows]
        cols = 3
        limit = 1990
        bodies: list[str] = []
        lines: list[str] = []
        page_len = 0
        row: list[str] = []

        def add_line(line: str) -> None:
            nonlocal page_len
            cost = len(line) + 1 + (len(header) + 2 if lines else len(header))
            if lines and page_len + cost > limit:
                bodies.append("\n".join(lines))
                lines.clear()
                page_len = 0
                cost = len(line) + 1 + len(header)
            lines.append(line)
            page_len += cost

        for entry in cells:
            row.append(entry)
            if len(row) == cols:
                # rstrip only removes the trailing padding of the last cell.
                add_line("  ".join(row).rstrip())
                row = []
        if row:
            add_line("  ".join(row).rstrip())
        if lines:
            bodies.append("\n".join(lines))
        return bodies

    async def _start_browse(self, command_msg, header, rows, page: int) -> None:
        """Show one page of a listing and enable bare-number page turning.

        Posts the requested page and registers a browse session for the
        channel; the command message is deleted so the channel stays clean.
        Page 1 is shown by default (fixing the old behaviour of dumping every
        page at once).
        """
        bodies = self._format_bodies(header, rows)
        total = len(bodies)
        if total == 0:
            await command_msg.send(f"{header} (none)")
            return
        # Clamp an out-of-range page to the nearest valid one rather than
        # erroring; bare numbers below are validated in _handle_page_turn.
        page = min(max(page, 1), total)
        channel = await self._get_channel(command_msg.channel_id)
        page_msg = await channel.send(
            f"{header} — page {page}/{total}\n{bodies[page - 1]}"
        )
        self._browse[str(command_msg.channel_id)] = _Browse(
            header=header, total=total, bodies=bodies,
            command_msg=command_msg, last_msg=page_msg,
        )
        await self._safe_delete(command_msg)

    async def _handle_page_turn(self, message, number: int) -> None:
        """Advance the active browse session for a bare-number message.

        Deletes the previously shown page (if any) and the number message, then
        posts the requested page. No-op if this channel isn't browsing.
        """
        channel_id = str(message.channel_id)
        session = self._browse.get(channel_id)
        if not session:
            return
        if number < 1 or number > session.total:
            err = await (await self._get_channel(channel_id)).send(
                f"📄 Only {session.total} page(s) available."
            )
            await self._safe_delete(err)
            await self._safe_delete(message)
            return
        if session.last_msg is not None:
            await self._safe_delete(session.last_msg)
        channel = await self._get_channel(channel_id)
        page_msg = await channel.send(
            f"{session.header} — page {number}/{session.total}\n{session.bodies[number - 1]}"
        )
        session.last_msg = page_msg
        await self._safe_delete(message)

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
        if not self._require_admin(ctx):
            return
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
        if not self._require_admin(ctx):
            return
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

    # -- topup -------------------------------------------------------------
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

    # -- auth --------------------------------------------------------------
    async def _cmd_auth(self, ctx, args=None) -> None:
        """Admin-only: manage the set of users allowed to use the bot.

        `!grizzly auth add <id>` / `remove <id>` manage the allowlist at
        runtime; `!grizzly auth list` shows it. Empty allowlist = open to
        everyone. Runtime edits are in-memory (survive a restart only if the
        list is also in `config.json`).
        """
        if not self._require_admin(ctx):
            return
        args = args or []
        if not args:
            await ctx.send(
                "**Grizzly Auth Commands**\n"
                "- `!grizzly auth list` - list allowed account ids\n"
                "- `!grizzly auth add <id>` - allow a user (runtime)\n"
                "- `!grizzly auth remove <id>` - remove a user (runtime)\n"
                "When the list is empty the bot accepts everyone."
            )
            return

        action = args[0].lower()
        if action == "list":
            allowed = ", ".join(self.authenticated_ids) or "(none — open to all)"
            return await ctx.send(f"🔑 Allowed account ids ({len(self.authenticated_ids)}): `{allowed}`")

        if action == "add":
            if not args[1]:
                return await ctx.send("Provide an id: `!grizzly auth add <id>`")
            new_id = str(args[1]).strip()
            if new_id in self.authenticated_ids:
                return await ctx.send(f"`{new_id}` is already allowed.")
            self.authenticated_ids.add(new_id)
            return await ctx.send(f"✅ Allowed `{new_id}` ({len(self.authenticated_ids)} total).")

        if action == "remove":
            if not args[1]:
                return await ctx.send("Provide an id: `!grizzly auth remove <id>`")
            old_id = str(args[1]).strip()
            if old_id not in self.authenticated_ids:
                return await ctx.send(f"`{old_id}` is not allowed.")
            self.authenticated_ids.discard(old_id)
            return await ctx.send(f"✅ Removed `{old_id}` ({len(self.authenticated_ids)} total).")

        return await ctx.send(f"Unknown auth subcommand `{action}`.")

    # -- admin -------------------------------------------------------------
    async def _cmd_admin(self, ctx, args=None) -> None:
        """Admin-only commands (mirrors Fluxcord's ``AdminAccountIds``).

        `!grizzly admin add <id>` / `remove <id>` manage the admin list at
        runtime; `!grizzly admin list` shows it. Runtime edits are in-memory
        (survive a restart only if the list is also in `config.json`).
        """
        if not self._is_admin(ctx):
            await ctx.send("🚫 Admins only.")
            return

        args = args or []
        if not args:
            return await ctx.send(
                "**Grizzly Admin Commands**\n"
                "- `!grizzly admin list` - list admin account ids\n"
                "- `!grizzly admin add <id>` - add an admin id (runtime)\n"
                "- `!grizzly admin remove <id>` - remove an admin id (runtime)"
            )

        action = args[0].lower()
        if action == "list":
            admins = ", ".join(self.admin_ids) or "(none)"
            return await ctx.send(f"👑 Admin account ids ({len(self.admin_ids)}): `{admins}`")

        if action == "add":
            if not args[1]:
                return await ctx.send("Provide an admin id: `!grizzly admin add <id>`")
            new_id = str(args[1]).strip()
            if new_id in self.admin_ids:
                return await ctx.send(f"`{new_id}` is already an admin.")
            self.admin_ids.add(new_id)
            return await ctx.send(f"✅ Added admin `{new_id}` ({len(self.admin_ids)} total).")

        if action == "remove":
            if not args[1]:
                return await ctx.send("Provide an admin id: `!grizzly admin remove <id>`")
            old_id = str(args[1]).strip()
            if old_id not in self.admin_ids:
                return await ctx.send(f"`{old_id}` is not an admin.")
            self.admin_ids.discard(old_id)
            return await ctx.send(f"✅ Removed admin `{old_id}` ({len(self.admin_ids)} total).")

        return await ctx.send(f"Unknown admin subcommand `{action}`.")

    # -- runtime -----------------------------------------------------------
    def run(self) -> None:
        # Initialise the stop flag before the event loop starts.
        self._stop_requested = False
        logging.basicConfig(
            level=self.config.log_level,
            format="%(asctime)s | %(levelname)s | %(threadName)s | %(message)s",
        )
        LOG.info("starting: default country=%s price=%s workers=%d auth=%s",
                 self.config.default_country, self.config.max_price_default,
                 self.config.workers,
                 "open" if not self.authenticated_ids else "allowlist")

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
