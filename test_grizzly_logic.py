"""Logic tests for grizzly bot.py. Run with: python3 test_grizzly_logic.py"""
import asyncio
import os

os.environ.update(
    GRIZZLY_API_KEY="x", FLUXER_TOKEN="x", FLUXER_CHANNEL_ID="x",
    GRIZZLY_PREFIX="!grizzly", GRIZZLY_MAX_PRICE="999", THREADS="2",
    POLL_INTERVAL="1.0", REQUEST_TIMEOUT_SECONDS="10.0",
    MAX_REQUEST_INTERVAL="5.0", LOG_LEVEL="INFO",
)
import bot  # noqa: E402


class FakeGC:
    def __init__(self, responses):
        self.responses = responses
        self.n = 0
        self.service = self.country = ""

    def set_target(self, s, c, m):
        self.service, self.country = s, c

    def fetch(self):
        r = self.responses[min(self.n, len(self.responses) - 1)]
        self.n += 1
        return r


def build_cfg():
    return bot.Config.from_env()


def test_params():
    gc = bot.GrizzlyClient("k", "https://x", 10.0)
    gc.set_target("wx", "62", "2.0")
    assert gc.params["service"] == "wx"
    assert gc.params["country"] == "62"
    assert gc.params["maxPrice"] == "2.0"
    assert gc.params["action"] == "getNumber"
    print("test_params OK")


def test_parse():
    assert bot.GrizzlyClient.parse("ACCESS_NUMBER:abc:+15551234567") == ("abc", "+15551234567")
    assert bot.GrizzlyClient.parse("NO_NUMBERS") is None
    assert bot.GrizzlyClient.parse("ACCESS_NUMBER:only") is None
    print("test_parse OK")


def test_acquisition_success():
    async def go():
        return await getattr(bot,'acquire')(FakeGC(["ACCESS_NUMBER:ACT-99:+6281234567"]), build_cfg(), cap=10.0)
    res = asyncio.run(go())
    assert res.error is None, res
    assert res.phone_number == "+6281234567"
    assert res.activation_id == "ACT-99"
    assert res.poll_count == 1
    print("test_acquisition_success OK")


def test_acquisition_retry_then_success():
    async def go():
        return await getattr(bot,'acquire')(FakeGC(["NO_NUMBERS", "ACCESS_NUMBER:A:+1"]), build_cfg(), cap=10.0)
    res = asyncio.run(go())
    assert res.error is None and res.phone_number == "+1" and res.poll_count == 2, res
    print("test_acquisition_retry_then_success OK")


def test_acquisition_no_numbers():
    # NO_NUMBERS is transient: Grizzly keeps the request open and returns a
    # number on a later poll. With only NO_NUMBERS we keep polling until the cap.
    async def go():
        return await getattr(bot,'acquire')(FakeGC(["NO_NUMBERS", "NO_NUMBERS"]), build_cfg(), cap=0.2)
    res = asyncio.run(go())
    assert res.error == "timeout", res
    print("test_acquisition_no_numbers OK")


def test_acquisition_timeout():
    async def hang(grizzly, config):
        await asyncio.sleep(60)
        return bot.Acquisition()
    orig = bot._poll_loop
    bot._poll_loop = hang
    try:
        async def go():
            return await getattr(bot,'acquire')(bot.GrizzlyClient("k", "x", 10.0), build_cfg(), cap=0.2)
        res = asyncio.run(go())
    finally:
        bot._poll_loop = orig
    assert res.error == "timeout", res
    print("test_acquisition_timeout OK")


def test_bot_constructs():
    gb = bot.GrizzlyBot(build_cfg())
    assert "grizzly" in gb.bot._commands
    # "!grizzly" splits into command_prefix="!" + command_name="grizzly"
    print("test_bot_constructs OK")


class FakeResp:
    """Fake requests.Response carrying a preset body."""
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_client_get_services():
    c = bot.GrizzlyClient("k", "https://x", 10.0)
    c.session.get = lambda *a, **k: FakeResp('{"services":[{"code":"kt","name":"KakaoTalk"}]}')
    services = c.get_services()
    assert services == [{"code": "kt", "name": "KakaoTalk"}], services
    print("test_client_get_services OK")


def test_client_get_countries():
    c = bot.GrizzlyClient("k", "https://x", 10.0)
    c.session.get = lambda *a, **k: FakeResp('{"countries":[{"id":22,"rus":"India"}]}')
    countries = c.get_countries()
    assert countries == [{"id": 22, "rus": "India"}], countries
    print("test_client_get_countries OK")


def test_client_get_prices():
    c = bot.GrizzlyClient("k", "https://x", 10.0)
    c.session.get = lambda *a, **k: FakeResp('{"Country":{"Service":{"cost":0.4,"count":5}}}')
    prices = c.get_prices("wx", "62")
    assert prices == {"Country": {"Service": {"cost": 0.4, "count": 5}}}, prices
    print("test_client_get_prices OK")


def test_client_get_balance():
    c = bot.GrizzlyClient("k", "https://x", 10.0)
    c.session.get = lambda *a, **k: FakeResp("ACCESS_BALANCE:12.50")
    assert c.get_balance() == "ACCESS_BALANCE:12.50"
    print("test_client_get_balance OK")


def test_client_get_status_v2():
    c = bot.GrizzlyClient("k", "https://x", 10.0)
    c.session.get = lambda *a, **k: FakeResp('{"verificationType":2,"sms":{"dateTime":"2026-02-26 12:05:55","code":"852508","text":"852508"}}')
    res = c.get_status_v2("583924716")
    assert res["json"]["sms"]["code"] == "852508", res
    print("test_client_get_status_v2 OK")


def test_client_set_status():
    c = bot.GrizzlyClient("k", "https://x", 10.0)
    c.session.get = lambda *a, **k: FakeResp("ACCESS_ACTIVATION")
    assert c.set_status("12345", "6") == "ACCESS_ACTIVATION"
    print("test_client_set_status OK")


if __name__ == "__main__":
    test_params()
    test_parse()
    test_acquisition_success()
    test_acquisition_retry_then_success()
    test_acquisition_no_numbers()
    test_acquisition_timeout()
    test_bot_constructs()
    test_client_get_services()
    test_client_get_countries()
    test_client_get_prices()
    test_client_get_balance()
    test_client_get_status_v2()
    test_client_set_status()
    print("ALL LOGIC TESTS PASSED")
