"""Entry point for MRKT Trading Bot."""

import asyncio
import sys

import structlog

from mrkt_bot.bot.app import BotApp
from mrkt_bot.config import load_config

structlog.configure(
    processors=[
        structlog.dev.ConsoleRenderer(),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(20),
)


def main() -> None:
    config = load_config()

    if not config.telegram.bot_token:
        print("ERROR: BOT_TOKEN not set in .env")
        sys.exit(1)
    if not config.mrkt.access_token:
        print("ERROR: MRKT_ACCESS_TOKEN not set in .env")
        sys.exit(1)
    if not config.telegram.admin_ids:
        print("WARNING: ADMIN_IDS not set — no one will have access to the bot")

    app = BotApp(config)
    asyncio.run(app.start())


if __name__ == "__main__":
    main()
