from __future__ import annotations

import logging
import sys

from .bot import ScrobblerBot
from .config import Settings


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
    bot.run(settings.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
