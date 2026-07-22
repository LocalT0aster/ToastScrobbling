from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LastFmAccount:
    discord_user_id: int
    username: str
    encrypted_session_key: bytes


@dataclass(frozen=True, slots=True)
class PendingLink:
    discord_user_id: int
    token: str
    expires_at: int


@dataclass(frozen=True, slots=True)
class QueuedScrobble:
    id: int
    discord_user_id: int
    guild_id: int
    voice_channel_id: int
    artist: str
    title: str
    album: str | None
    duration_seconds: int
    started_at: int
    attempts: int


@dataclass(frozen=True, slots=True)
class ThreadCleanupSchedule:
    thread_id: int
    guild_id: int
    marker_message_id: int
    enabled_by_user_id: int
    next_cleanup_at: int


@dataclass(frozen=True, slots=True)
class ScrobbleQueueStats:
    pending: int
    processing: int
    retry: int
    completed: int
    dead: int


@dataclass(frozen=True, slots=True)
class PlaybackSummary:
    active_tracks: int
    listeners: int
    queued_user_ids: int
