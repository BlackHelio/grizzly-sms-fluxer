"""E2E wiring check: full command dispatch via fluxer's _process_commands."""
import asyncio
import os

os.environ.update(
    GRIZZLY_API_KEY="d", FLUXER_TOKEN="d", FLUXER_CHANNEL_ID="d",
    GRIZZLY_PREFIX="!grizzly", GRIZZLY_MAX_PRICE="999", THREADS="2",
    POLL_INTERVAL="1.0", REQUEST_TIMEOUT_SECONDS="10.0",
    MAX_REQUEST_INTERVAL="5.0", LOG_LEVEL="INFO",
)
import bot  # noqa: E402


class FakeUser:
    def __init__(self, name="tester"):
        self.username = name
        self.bot = False


class FakeMessage:
    def __init__(self, content, author="tester"):
        self.content = content
        self.author = FakeUser(author)
        self.channel_id = 1
        self.id = 1
        self.guild_id = 1
        self.sent = []

    async def send(self, content, **kwargs):
        self.sent.append(content)


async def run():
    gb = bot.GrizzlyBot(bot.Config.from_env())
    print("command_prefix =", repr(gb.bot.command_prefix))
    print("registered commands =", list(gb.bot._commands))

    # Case 1: help
    m = FakeMessage("!grizzly help")
    print("\n--- !grizzly help ---")
    await gb.bot._process_commands(m)
    assert any("Grizzly SMS Commands" in s for s in m.sent), m.sent

    # Case 2: acquire (monkeypatch acquire so it returns instantly)
    original_acquire = getattr(bot, 'acquire', None)
    sent_log = []
    async def fake_acquire(grizzly, config, cap=120.0):
        return bot.Acquisition(activation_id="ACT-XYZ", phone_number="+628123",
                               service="wx", country="62", poll_count=3)
    bot.acquire = fake_acquire
    try:
        m2 = FakeMessage("!grizzly wx 62 2.0", "bob")
        print("\n--- !grizzly wx 62 2.0 ---")
        await gb.bot._process_commands(m2)
        print("[sent messages]")
        for s in m2.sent:
            print("  ", s[:70].replace("\n", " "))
        assert any("Requesting number" in s for s in m2.sent), m2.sent
        assert any("Number acquired" in s for s in m2.sent), m2.sent
        assert any("ACT-XYZ" in s for s in m2.sent), m2.sent
        assert any("bob" in s for s in m2.sent), m2.sent
    finally:
        if original_acquire is not None:
            bot.acquire = original_acquire

    print("\nE2E WIRING OK")


asyncio.run(asyncio.wait_for(run(), timeout=15))
