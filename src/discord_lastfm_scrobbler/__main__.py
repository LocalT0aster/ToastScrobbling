from __future__ import annotations

import asyncio
import logging
import sys

from .bot import ScrobblerBot
from .config import Settings
from .net import build_socks_connector


def main() -> None:
    try:
        settings = Settings.from_env()
    except (TypeError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    level_name = settings.log_level.strip().upper()
    level = getattr(logging, level_name, None)
    if not isinstance(level, int):
        print(f"Unknown LOG_LEVEL {settings.log_level!r}; falling back to INFO.", file=sys.stderr)
        level = logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    bot = ScrobblerBot(settings)

    async def runner() -> None:
        # The SOCKS connector must be built inside the running loop, so it is
        # assigned here (before login) rather than in ScrobblerBot.__init__.
        async with bot:
            if settings.socks_proxy_url:
                connector = build_socks_connector(settings.socks_proxy_url)
                if connector is not None:
                    bot.http.connector = connector
            await bot.start(settings.discord_token)

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
