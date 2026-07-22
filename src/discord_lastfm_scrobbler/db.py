from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from pathlib import Path
from types import TracebackType
from typing import Self

from .models import (
    LastFmAccount,
    PendingLink,
    QueuedScrobble,
    ScrobbleQueueStats,
    ThreadCleanupSchedule,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lastfm_accounts (
    discord_user_id INTEGER PRIMARY KEY,
    lastfm_username TEXT NOT NULL,
    encrypted_session_key BLOB NOT NULL,
    linked_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_links (
    discord_user_id INTEGER PRIMARY KEY,
    token TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS scrobble_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    unique_key TEXT NOT NULL UNIQUE,
    discord_user_id INTEGER NOT NULL,
    guild_id INTEGER NOT NULL,
    voice_channel_id INTEGER NOT NULL,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    album TEXT,
    duration_seconds INTEGER NOT NULL,
    started_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at INTEGER NOT NULL,
    completed_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_scrobble_queue_due
ON scrobble_queue(status, next_attempt_at);

CREATE TABLE IF NOT EXISTS thread_cleanup_schedules (
    thread_id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    marker_message_id INTEGER NOT NULL,
    enabled_by_user_id INTEGER NOT NULL,
    next_cleanup_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_thread_cleanup_due
ON thread_cleanup_schedules(next_cleanup_at);
"""


class Database:
    """Small async facade over SQLite using a single serialized worker connection."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._connection: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    async def connect(self) -> None:
        await asyncio.to_thread(self._connect_sync)

    def _connect_sync(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path, check_same_thread=False, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.executescript(_SCHEMA)
        connection.execute("UPDATE scrobble_queue SET status = 'retry' WHERE status = 'processing'")
        connection.commit()
        self._connection = connection

    async def close(self) -> None:
        await asyncio.to_thread(self._close_sync)

    def _close_sync(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def _conn(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("Database is not connected")
        return self._connection

    async def store_pending_link(self, user_id: int, token: str, expires_at: int) -> None:
        await asyncio.to_thread(self._store_pending_link_sync, user_id, token, expires_at)

    def _store_pending_link_sync(self, user_id: int, token: str, expires_at: int) -> None:
        with self._lock, self._conn():
            self._conn().execute(
                """
                INSERT INTO pending_links(discord_user_id, token, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(discord_user_id) DO UPDATE SET
                    token = excluded.token,
                    expires_at = excluded.expires_at
                """,
                (user_id, token, expires_at),
            )

    async def get_pending_link(self, user_id: int) -> PendingLink | None:
        return await asyncio.to_thread(self._get_pending_link_sync, user_id)

    def _get_pending_link_sync(self, user_id: int) -> PendingLink | None:
        now = int(time.time())
        with self._lock, self._conn():
            self._conn().execute("DELETE FROM pending_links WHERE expires_at < ?", (now,))
            row = (
                self._conn()
                .execute(
                    """
                SELECT discord_user_id, token, expires_at
                FROM pending_links
                WHERE discord_user_id = ?
                """,
                    (user_id,),
                )
                .fetchone()
            )
        if row is None:
            return None
        return PendingLink(
            discord_user_id=int(row["discord_user_id"]),
            token=str(row["token"]),
            expires_at=int(row["expires_at"]),
        )

    async def delete_pending_link(self, user_id: int) -> None:
        await asyncio.to_thread(self._delete_pending_link_sync, user_id)

    def _delete_pending_link_sync(self, user_id: int) -> None:
        with self._lock, self._conn():
            self._conn().execute("DELETE FROM pending_links WHERE discord_user_id = ?", (user_id,))

    async def upsert_account(
        self, user_id: int, username: str, encrypted_session_key: bytes
    ) -> None:
        await asyncio.to_thread(self._upsert_account_sync, user_id, username, encrypted_session_key)

    def _upsert_account_sync(
        self, user_id: int, username: str, encrypted_session_key: bytes
    ) -> None:
        with self._lock, self._conn():
            self._conn().execute(
                """
                INSERT INTO lastfm_accounts(
                    discord_user_id,
                    lastfm_username,
                    encrypted_session_key,
                    linked_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(discord_user_id) DO UPDATE SET
                    lastfm_username = excluded.lastfm_username,
                    encrypted_session_key = excluded.encrypted_session_key,
                    linked_at = excluded.linked_at
                """,
                (user_id, username, encrypted_session_key, int(time.time())),
            )

    async def get_account(self, user_id: int) -> LastFmAccount | None:
        return await asyncio.to_thread(self._get_account_sync, user_id)

    def _get_account_sync(self, user_id: int) -> LastFmAccount | None:
        with self._lock:
            row = (
                self._conn()
                .execute(
                    """
                SELECT discord_user_id, lastfm_username, encrypted_session_key
                FROM lastfm_accounts
                WHERE discord_user_id = ?
                """,
                    (user_id,),
                )
                .fetchone()
            )
        if row is None:
            return None
        return LastFmAccount(
            discord_user_id=int(row["discord_user_id"]),
            username=str(row["lastfm_username"]),
            encrypted_session_key=bytes(row["encrypted_session_key"]),
        )

    async def get_linked_user_ids(self, user_ids: set[int]) -> set[int]:
        return await asyncio.to_thread(self._get_linked_user_ids_sync, user_ids)

    def _get_linked_user_ids_sync(self, user_ids: set[int]) -> set[int]:
        if not user_ids:
            return set()
        placeholders = ",".join("?" for _ in user_ids)
        with self._lock:
            rows = (
                self._conn()
                .execute(
                    f"SELECT discord_user_id FROM lastfm_accounts "
                    f"WHERE discord_user_id IN ({placeholders})",
                    tuple(user_ids),
                )
                .fetchall()
            )
        return {int(row["discord_user_id"]) for row in rows}

    async def delete_account(self, user_id: int) -> bool:
        return await asyncio.to_thread(self._delete_account_sync, user_id)

    def _delete_account_sync(self, user_id: int) -> bool:
        with self._lock, self._conn():
            cursor = self._conn().execute(
                "DELETE FROM lastfm_accounts WHERE discord_user_id = ?", (user_id,)
            )
            changed = cursor.rowcount > 0
            self._conn().execute("DELETE FROM pending_links WHERE discord_user_id = ?", (user_id,))
        return changed

    async def enqueue_scrobble(
        self,
        *,
        unique_key: str,
        discord_user_id: int,
        guild_id: int,
        voice_channel_id: int,
        artist: str,
        title: str,
        album: str | None,
        duration_seconds: int,
        started_at: int,
    ) -> bool:
        return await asyncio.to_thread(
            self._enqueue_scrobble_sync,
            unique_key,
            discord_user_id,
            guild_id,
            voice_channel_id,
            artist,
            title,
            album,
            duration_seconds,
            started_at,
        )

    def _enqueue_scrobble_sync(
        self,
        unique_key: str,
        discord_user_id: int,
        guild_id: int,
        voice_channel_id: int,
        artist: str,
        title: str,
        album: str | None,
        duration_seconds: int,
        started_at: int,
    ) -> bool:
        with self._lock, self._conn():
            cursor = self._conn().execute(
                """
                INSERT OR IGNORE INTO scrobble_queue(
                    unique_key,
                    discord_user_id,
                    guild_id,
                    voice_channel_id,
                    artist,
                    title,
                    album,
                    duration_seconds,
                    started_at,
                    status,
                    next_attempt_at,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?)
                """,
                (
                    unique_key,
                    discord_user_id,
                    guild_id,
                    voice_channel_id,
                    artist,
                    title,
                    album,
                    duration_seconds,
                    started_at,
                    int(time.time()),
                ),
            )
            return cursor.rowcount > 0

    async def claim_due_scrobbles(self, limit: int = 25) -> list[QueuedScrobble]:
        return await asyncio.to_thread(self._claim_due_scrobbles_sync, limit)

    def _claim_due_scrobbles_sync(self, limit: int) -> list[QueuedScrobble]:
        now = int(time.time())
        with self._lock:
            connection = self._conn()
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute(
                    """
                    SELECT id,
                           discord_user_id,
                           guild_id,
                           voice_channel_id,
                           artist,
                           title,
                           album,
                           duration_seconds,
                           started_at,
                           attempts
                    FROM scrobble_queue
                    WHERE status IN ('pending', 'retry')
                      AND next_attempt_at <= ?
                    ORDER BY id
                    LIMIT ?
                    """,
                    (now, limit),
                ).fetchall()
                ids = [int(row["id"]) for row in rows]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    connection.execute(
                        f"UPDATE scrobble_queue SET status = 'processing' "
                        f"WHERE id IN ({placeholders})",
                        tuple(ids),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        return [
            QueuedScrobble(
                id=int(row["id"]),
                discord_user_id=int(row["discord_user_id"]),
                guild_id=int(row["guild_id"]),
                voice_channel_id=int(row["voice_channel_id"]),
                artist=str(row["artist"]),
                title=str(row["title"]),
                album=str(row["album"]) if row["album"] is not None else None,
                duration_seconds=int(row["duration_seconds"]),
                started_at=int(row["started_at"]),
                attempts=int(row["attempts"]),
            )
            for row in rows
        ]

    async def mark_scrobble_completed(self, queue_id: int) -> None:
        await asyncio.to_thread(self._mark_scrobble_completed_sync, queue_id)

    def _mark_scrobble_completed_sync(self, queue_id: int) -> None:
        with self._lock, self._conn():
            self._conn().execute(
                """
                UPDATE scrobble_queue
                SET status = 'completed', completed_at = ?, last_error = NULL
                WHERE id = ?
                """,
                (int(time.time()), queue_id),
            )

    async def mark_scrobble_retry(
        self, queue_id: int, *, attempts: int, next_attempt_at: int, error: str
    ) -> None:
        await asyncio.to_thread(
            self._mark_scrobble_retry_sync,
            queue_id,
            attempts,
            next_attempt_at,
            error,
        )

    def _mark_scrobble_retry_sync(
        self, queue_id: int, attempts: int, next_attempt_at: int, error: str
    ) -> None:
        with self._lock, self._conn():
            self._conn().execute(
                """
                UPDATE scrobble_queue
                SET status = 'retry',
                    attempts = ?,
                    next_attempt_at = ?,
                    last_error = ?
                WHERE id = ?
                """,
                (attempts, next_attempt_at, error[:1000], queue_id),
            )

    async def mark_scrobble_dead(self, queue_id: int, *, error: str) -> None:
        await asyncio.to_thread(self._mark_scrobble_dead_sync, queue_id, error)

    def _mark_scrobble_dead_sync(self, queue_id: int, error: str) -> None:
        with self._lock, self._conn():
            self._conn().execute(
                """
                UPDATE scrobble_queue
                SET status = 'dead', last_error = ?
                WHERE id = ?
                """,
                (error[:1000], queue_id),
            )

    async def scrobble_queue_stats(self) -> ScrobbleQueueStats:
        return await asyncio.to_thread(self._scrobble_queue_stats_sync)

    def _scrobble_queue_stats_sync(self) -> ScrobbleQueueStats:
        counts: dict[str, int] = {
            "pending": 0,
            "processing": 0,
            "retry": 0,
            "completed": 0,
            "dead": 0,
        }
        with self._lock:
            rows = (
                self._conn()
                .execute("SELECT status, COUNT(*) AS n FROM scrobble_queue GROUP BY status")
                .fetchall()
            )
        for row in rows:
            key = str(row["status"])
            if key in counts:
                counts[key] = int(row["n"])
        return ScrobbleQueueStats(**counts)

    async def upsert_thread_cleanup(
        self,
        *,
        thread_id: int,
        guild_id: int,
        marker_message_id: int,
        enabled_by_user_id: int,
        next_cleanup_at: int,
    ) -> None:
        await asyncio.to_thread(
            self._upsert_thread_cleanup_sync,
            thread_id,
            guild_id,
            marker_message_id,
            enabled_by_user_id,
            next_cleanup_at,
        )

    def _upsert_thread_cleanup_sync(
        self,
        thread_id: int,
        guild_id: int,
        marker_message_id: int,
        enabled_by_user_id: int,
        next_cleanup_at: int,
    ) -> None:
        now = int(time.time())
        with self._lock, self._conn():
            self._conn().execute(
                """
                INSERT INTO thread_cleanup_schedules(
                    thread_id,
                    guild_id,
                    marker_message_id,
                    enabled_by_user_id,
                    next_cleanup_at,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    guild_id = excluded.guild_id,
                    marker_message_id = excluded.marker_message_id,
                    enabled_by_user_id = excluded.enabled_by_user_id,
                    next_cleanup_at = excluded.next_cleanup_at,
                    updated_at = excluded.updated_at
                """,
                (
                    thread_id,
                    guild_id,
                    marker_message_id,
                    enabled_by_user_id,
                    next_cleanup_at,
                    now,
                    now,
                ),
            )

    async def get_thread_cleanup(self, thread_id: int) -> ThreadCleanupSchedule | None:
        return await asyncio.to_thread(self._get_thread_cleanup_sync, thread_id)

    def _get_thread_cleanup_sync(self, thread_id: int) -> ThreadCleanupSchedule | None:
        with self._lock:
            row = (
                self._conn()
                .execute(
                    """
                SELECT thread_id,
                       guild_id,
                       marker_message_id,
                       enabled_by_user_id,
                       next_cleanup_at
                FROM thread_cleanup_schedules
                WHERE thread_id = ?
                """,
                    (thread_id,),
                )
                .fetchone()
            )
        return self._thread_cleanup_from_row(row) if row is not None else None

    async def list_due_thread_cleanups(
        self,
        *,
        now: int,
        limit: int = 25,
    ) -> list[ThreadCleanupSchedule]:
        return await asyncio.to_thread(self._list_due_thread_cleanups_sync, now, limit)

    def _list_due_thread_cleanups_sync(
        self,
        now: int,
        limit: int,
    ) -> list[ThreadCleanupSchedule]:
        with self._lock:
            rows = (
                self._conn()
                .execute(
                    """
                SELECT thread_id,
                       guild_id,
                       marker_message_id,
                       enabled_by_user_id,
                       next_cleanup_at
                FROM thread_cleanup_schedules
                WHERE next_cleanup_at <= ?
                ORDER BY next_cleanup_at, thread_id
                LIMIT ?
                """,
                    (now, limit),
                )
                .fetchall()
            )
        return [self._thread_cleanup_from_row(row) for row in rows]

    async def reschedule_thread_cleanup(
        self,
        thread_id: int,
        *,
        next_cleanup_at: int,
    ) -> None:
        await asyncio.to_thread(
            self._reschedule_thread_cleanup_sync,
            thread_id,
            next_cleanup_at,
        )

    def _reschedule_thread_cleanup_sync(
        self,
        thread_id: int,
        next_cleanup_at: int,
    ) -> None:
        with self._lock, self._conn():
            self._conn().execute(
                """
                UPDATE thread_cleanup_schedules
                SET next_cleanup_at = ?, updated_at = ?
                WHERE thread_id = ?
                """,
                (next_cleanup_at, int(time.time()), thread_id),
            )

    async def delete_thread_cleanup(self, thread_id: int) -> bool:
        return await asyncio.to_thread(self._delete_thread_cleanup_sync, thread_id)

    def _delete_thread_cleanup_sync(self, thread_id: int) -> bool:
        with self._lock, self._conn():
            cursor = self._conn().execute(
                "DELETE FROM thread_cleanup_schedules WHERE thread_id = ?",
                (thread_id,),
            )
            return cursor.rowcount > 0

    @staticmethod
    def _thread_cleanup_from_row(row: sqlite3.Row) -> ThreadCleanupSchedule:
        return ThreadCleanupSchedule(
            thread_id=int(row["thread_id"]),
            guild_id=int(row["guild_id"]),
            marker_message_id=int(row["marker_message_id"]),
            enabled_by_user_id=int(row["enabled_by_user_id"]),
            next_cleanup_at=int(row["next_cleanup_at"]),
        )
