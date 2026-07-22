from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from .crypto import SessionCipher
from .db import Database
from .lastfm import LastFmClient, LastFmError, LastFmIgnoredError
from .models import QueuedScrobble

logger = logging.getLogger(__name__)


class ScrobbleWorker:
    def __init__(
        self,
        database: Database,
        lastfm: LastFmClient,
        cipher: SessionCipher,
        *,
        interval_seconds: float,
    ) -> None:
        self._database = database
        self._lastfm = lastfm
        self._cipher = cipher
        self._interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def start(self) -> asyncio.Task[None] | None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="lastfm-scrobble-worker")
        return self._task

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while not self._closed:
            try:
                await self._drain_once()
                await asyncio.sleep(self._interval_seconds)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Scrobble worker iteration failed")
                await asyncio.sleep(self._interval_seconds)

    async def _drain_once(self) -> None:
        for scrobble in await self._database.claim_due_scrobbles():
            await self._submit(scrobble)

    async def _submit(self, scrobble: QueuedScrobble) -> None:
        account = await self._database.get_account(scrobble.discord_user_id)
        if account is None:
            logger.warning(
                "Dropping scrobble %s: Discord user %s no longer has a linked Last.fm account.",
                scrobble.id,
                scrobble.discord_user_id,
            )
            await self._database.mark_scrobble_dead(
                scrobble.id, error="Discord user no longer has a linked Last.fm account"
            )
            return

        try:
            session_key = self._cipher.decrypt(account.encrypted_session_key)
            await self._lastfm.scrobble(
                session_key=session_key,
                artist=scrobble.artist,
                title=scrobble.title,
                album=scrobble.album,
                duration_seconds=scrobble.duration_seconds,
                started_at=scrobble.started_at,
            )
        except LastFmIgnoredError as exc:
            await self._database.mark_scrobble_dead(scrobble.id, error=str(exc))
            logger.warning(
                "Last.fm ignored scrobble %s for user %s: %s",
                scrobble.id,
                scrobble.discord_user_id,
                exc,
            )
        except LastFmError as exc:
            attempts = scrobble.attempts + 1
            if exc.retryable and attempts < 10:
                delay = min(3600, 15 * (2 ** min(attempts - 1, 8)))
                await self._database.mark_scrobble_retry(
                    scrobble.id,
                    attempts=attempts,
                    next_attempt_at=int(time.time()) + delay,
                    error=str(exc),
                )
                logger.warning(
                    "Retrying scrobble %s in %ss after Last.fm error: %s",
                    scrobble.id,
                    delay,
                    exc,
                )
            else:
                await self._database.mark_scrobble_dead(scrobble.id, error=str(exc))
                if exc.code == 9:
                    logger.warning(
                        "Last.fm session is invalid for Discord user %s; they must link again",
                        scrobble.discord_user_id,
                    )
                else:
                    logger.error("Permanent Last.fm failure for scrobble %s: %s", scrobble.id, exc)
        except ValueError as exc:
            await self._database.mark_scrobble_dead(scrobble.id, error=str(exc))
            logger.error("Stored session-key decryption failed: %s", exc)
        else:
            await self._database.mark_scrobble_completed(scrobble.id)
            logger.info(
                "Scrobbled for @%s: %s — %s",
                account.username,
                scrobble.artist,
                scrobble.title,
            )
