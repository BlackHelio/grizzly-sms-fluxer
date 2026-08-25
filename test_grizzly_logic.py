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
        return await bot.acquire(FakeGC(["ACCESS_NUMBER:ACT-99:+6281234567"]), build_cfg(), cap=10.0)
    res = asyncio.run(go())
    assert res.error is None, res
    assert res.phone_number == "+6281234567"
    assert res.activation_id == "ACT-99"
    assert res.poll_count == 1
    print("test_acquisition_success OK")


def test_acquisition_retry_then_success():
    async def go():
        return await bot.acquire(FakeGC(["NO_NUMBERS", "ACCESS_NUMBER:A:+1"]), build_cfg(), cap=10.0)
    res = asyncio.run(go())
    assert res.error is None and res.phone_number == "+1" and res.poll_count == 2, res
    print("test_acquisition_retry_then_success OK")


def test_acquisition_no_numbers():
    # NO_NUMBERS is transient: Grizzly keeps the request open and returns a
    # number on a later poll. With only NO_NUMBERS we keep polling until the cap.
    async def go():
        return await bot.acquire(FakeGC(["NO_NUMBERS", "NO_NUMBERS"]), build_cfg(), cap=0.2)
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
            return await bot.acquire(bot.GrizzlyClient("k", "x", 10.0), build_cfg(), cap=0.2)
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


if __name__ == "__main__":
    test_params()
    test_parse()
    test_acquisition_success()
    test_acquisition_retry_then_success()
    test_acquisition_no_numbers()
    test_acquisition_timeout()
    test_bot_constructs()
    print("ALL LOGIC TESTS PASSED")
