"""Integration check: bot construction + command dispatch (no network)."""
import asyncio
import os

os.environ.update(
    GRIZZLY_API_KEY="d", FLUXER_TOKEN="d", FLUXER_CHANNEL_ID="d",
    GRIZZLY_PREFIX="!grizzly", GRIZZLY_MAX_PRICE="999", THREADS="2",
    POLL_INTERVAL="1.0", REQUEST_TIMEOUT_SECONDS="10.0",
    MAX_REQUEST_INTERVAL="5.0", LOG_LEVEL="INFO",
)
import bot  # noqa: E402


class Ctx:
    def __init__(self, content, author="tester"):
        self.content = content
        self.author = author
        self.sent = []

    async def send(self, text):
        self.sent.append(text)


async def test_help():
    gb = bot.GrizzlyBot(bot.Config.from_env())
    ctx = Ctx("!grizzly help")
    await gb.bot._commands["grizzly"](ctx)
    assert any("Grizzly SMS Commands" in s for s in ctx.sent), ctx.sent
    print("test_help OK")


async def test_acquisition_dispatch():
    gb = bot.GrizzlyBot(bot.Config.from_env())

    async def fake_acquire(grizzly, config, cap=120.0):
        return bot.Acquisition(activation_id="ACT-X", phone_number="+6281234",
                               service="wx", country="62", poll_count=3)

    bot.acquire = fake_acquire
    try:
        ctx = Ctx("!grizzly wx 62 2.0", "bob")
        await gb._start_acquisition(ctx, "wx", "62", "2.0")
    finally:
        bot.acquire = None
    assert ctx.sent, ctx.sent
    assert "🔄 Requesting number" in ctx.sent[0], ctx.sent[0]
    assert "Number acquired" in ctx.sent[1], ctx.sent[1]
    assert "ACT-X" in ctx.sent[1]
    print("test_acquisition_dispatch OK")


async def main():
    await test_help()
    await test_acquisition_dispatch()
    print("INTEGRATION OK")


if __name__ == "__main__":
    asyncio.run(main())
