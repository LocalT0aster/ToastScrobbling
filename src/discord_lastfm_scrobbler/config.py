from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def _parse_ids(name: str, *, required: bool) -> frozenset[int]:
    raw = os.getenv(name, "").strip()
    if not raw:
        if required:
            raise ValueError(f"Missing required environment variable: {name}")
        return frozenset()

    ids: set[int] = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            ids.add(int(item))
        except ValueError as exc:
            raise ValueError(f"{name} contains a non-numeric Discord ID: {item!r}") from exc
    if required and not ids:
        raise ValueError(f"{name} must contain at least one Discord user ID")
    return frozenset(ids)


def _parse_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


@dataclass(frozen=True, slots=True)
class Settings:
    discord_token: str
    lastfm_api_key: str
    lastfm_api_secret: str
    encryption_key: str
    music_bot_ids: frozenset[int]
    music_text_channel_ids: frozenset[int]
    database_path: Path
    log_level: str
    track_tick_seconds: float
    auth_token_ttl_seconds: int
    scrobble_worker_seconds: float
    thread_cleanup_check_seconds: float
    debug_music_messages: bool
    sync_guild_id: int | None
    socks_proxy_url: str | None
    pipeline_summary_seconds: float

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()

        sync_guild_raw = os.getenv("SYNC_GUILD_ID", "").strip()
        sync_guild_id = int(sync_guild_raw) if sync_guild_raw else None

        tick_seconds = float(os.getenv("TRACK_TICK_SECONDS", "2.0"))
        worker_seconds = float(os.getenv("SCROBBLE_WORKER_SECONDS", "5.0"))
        auth_ttl = int(os.getenv("AUTH_TOKEN_TTL_SECONDS", "3600"))
        cleanup_check_seconds = float(os.getenv("THREAD_CLEANUP_CHECK_SECONDS", "300"))
        if tick_seconds <= 0:
            raise ValueError("TRACK_TICK_SECONDS must be greater than zero")
        if worker_seconds <= 0:
            raise ValueError("SCROBBLE_WORKER_SECONDS must be greater than zero")
        if auth_ttl <= 0:
            raise ValueError("AUTH_TOKEN_TTL_SECONDS must be greater than zero")
        if cleanup_check_seconds <= 0:
            raise ValueError("THREAD_CLEANUP_CHECK_SECONDS must be greater than zero")

        pipeline_summary_seconds = float(os.getenv("PIPELINE_SUMMARY_SECONDS", "300"))
        if pipeline_summary_seconds < 0:
            raise ValueError(
                "PIPELINE_SUMMARY_SECONDS must be zero (to disable) or greater than zero"
            )

        socks_proxy_url = os.getenv("SOCKS_PROXY_URL", "").strip() or None

        database_path = Path(os.getenv("DATABASE_PATH", "data/scrobbler.sqlite3"))

        return cls(
            discord_token=_required("DISCORD_TOKEN"),
            lastfm_api_key=_required("LASTFM_API_KEY"),
            lastfm_api_secret=_required("LASTFM_API_SECRET"),
            encryption_key=_required("APP_ENCRYPTION_KEY"),
            music_bot_ids=_parse_ids("MUSIC_BOT_IDS", required=True),
            music_text_channel_ids=_parse_ids("MUSIC_TEXT_CHANNEL_IDS", required=False),
            database_path=database_path,
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            track_tick_seconds=tick_seconds,
            auth_token_ttl_seconds=auth_ttl,
            scrobble_worker_seconds=worker_seconds,
            thread_cleanup_check_seconds=cleanup_check_seconds,
            debug_music_messages=_parse_bool("DEBUG_MUSIC_MESSAGES"),
            sync_guild_id=sync_guild_id,
            socks_proxy_url=socks_proxy_url,
            pipeline_summary_seconds=pipeline_summary_seconds,
        )
