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

    # Case 2: acquire (monkeypatch acquire so it returns instantly). The new
    # balance gate calls get_balance_float before acquiring, so mock it too;
    # send_message is mocked so post-backs don't hit the real Fluxer API.
    original_acquire = getattr(bot, 'acquire', None)
    sent_log = []
    async def fake_acquire(grizzly, config, cap=120.0):
        return bot.Acquisition(activation_id="ACT-XYZ", phone_number="+628123",
                               service="wx", country="62", poll_count=3)
    bot.acquire = fake_acquire
    try:
        # Balance gate: give the client enough balance to pass the cap of 2.0.
        # get_balance_float is called via asyncio.to_thread(), so it must be a
        # plain (non-coroutine) function.
        def fake_balance():
            return 1000.0
        gb.grizzly.get_balance_float = fake_balance
        # Post-backs go to send_message; make them local no-ops.
        async def fake_send(channel_id, content=None, **kwargs):
            sent_log.append((channel_id, content))
        gb.bot.send_message = fake_send
        m2 = FakeMessage("!grizzly wx 62 2.0", "bob")
        print("\n--- !grizzly wx 62 2.0 ---")
        await gb.bot._process_commands(m2)
        print("[sent messages]")
        for s in m2.sent:
            print("  ", s[:70].replace("\n", " "))
        # The immediate "Requesting number" reply goes via ctx.send (m2.sent).
        # The "Number acquired" + balance post-backs go via send_message
        # (post to channel by ID, so they fire even after the command context
        # is gone) and are captured in sent_log.
        assert any("Requesting number" in s for s in m2.sent), m2.sent
        assert any("bob" in s for s in m2.sent), m2.sent
        assert any("Number acquired" in c for _, c in sent_log), sent_log
        assert any("ACT-XYZ" in c for _, c in sent_log), sent_log
        # Balance is always posted back after a purchase.
        assert any("💰" in c for _, c in sent_log), sent_log
    finally:
        if original_acquire is not None:
            bot.acquire = original_acquire

    print("\nE2E WIRING OK")


asyncio.run(asyncio.wait_for(run(), timeout=15))
