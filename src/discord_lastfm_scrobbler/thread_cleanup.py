from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta

import discord

from .db import Database
from .models import ThreadCleanupSchedule

logger = logging.getLogger(__name__)

WEEK_SECONDS = 7 * 24 * 60 * 60
FAILURE_RETRY_SECONDS = 60 * 60
_BULK_DELETE_CUTOFF = timedelta(days=13, hours=23)


class ThreadCleanupError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class WipeResult:
    deleted_messages: int
    first_message_id: int


@dataclass(frozen=True, slots=True)
class WeeklyCleanupResult:
    deleted_messages: int
    marker_message_id: int
    next_cleanup_at: int


def next_weekly_cleanup(previous_cleanup_at: int, now: int) -> int:
    """Return the first weekly occurrence strictly after ``now``."""
    if previous_cleanup_at <= 0:
        return now + WEEK_SECONDS
    missed_intervals = max(0, (now - previous_cleanup_at) // WEEK_SECONDS + 1)
    return previous_cleanup_at + missed_intervals * WEEK_SECONDS


def marker_content(next_cleanup_at: int) -> str:
    return (
        "🧹 **Weekly thread cleanup is enabled.**\n"
        "Messages after this marker are deleted every seven days. "
        "The thread's first message and this marker are always kept.\n"
        f"Next cleanup: <t:{next_cleanup_at}:F> (<t:{next_cleanup_at}:R>)"
    )


class ThreadCleanupService:
    def __init__(
        self,
        client: discord.Client,
        database: Database,
        *,
        check_interval_seconds: float,
    ) -> None:
        if check_interval_seconds <= 0:
            raise ValueError("Thread cleanup check interval must be greater than zero")
        self._client = client
        self._database = database
        self._check_interval_seconds = check_interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def start(self) -> asyncio.Task[None] | None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="thread-cleanup-worker")
        return self._task

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def wipe_thread(
        self,
        thread: discord.Thread,
        *,
        preserve_scheduled_marker: bool,
    ) -> WipeResult:
        protected_ids: set[int] = set()
        if preserve_scheduled_marker:
            schedule = await self._database.get_thread_cleanup(thread.id)
            if schedule is not None:
                protected_ids.add(schedule.marker_message_id)

        async with self._temporarily_unarchived(thread) as active_thread:
            return await self._wipe_unarchived(
                active_thread,
                protected_ids=protected_ids,
            )

    async def enable_weekly(
        self,
        thread: discord.Thread,
        *,
        enabled_by_user_id: int,
    ) -> WeeklyCleanupResult:
        now = int(time.time())
        next_cleanup_at = now + WEEK_SECONDS

        async with self._temporarily_unarchived(thread) as active_thread:
            existing = await self._database.get_thread_cleanup(thread.id)
            wipe_result = await self._wipe_unarchived(
                active_thread,
                protected_ids=set(),
            )

            if existing is not None:
                with contextlib.suppress(discord.NotFound):
                    old_marker = await active_thread.fetch_message(existing.marker_message_id)
                    await active_thread.delete_messages(
                        [old_marker],
                        reason="Replacing weekly cleanup marker",
                    )

            marker = await active_thread.send(
                marker_content(next_cleanup_at),
                allowed_mentions=discord.AllowedMentions.none(),
            )

        await self._database.upsert_thread_cleanup(
            thread_id=thread.id,
            guild_id=thread.guild.id,
            marker_message_id=marker.id,
            enabled_by_user_id=enabled_by_user_id,
            next_cleanup_at=next_cleanup_at,
        )
        return WeeklyCleanupResult(
            deleted_messages=wipe_result.deleted_messages,
            marker_message_id=marker.id,
            next_cleanup_at=next_cleanup_at,
        )

    async def disable_weekly(self, thread: discord.Thread) -> bool:
        schedule = await self._database.get_thread_cleanup(thread.id)
        if schedule is None:
            return False

        async with self._temporarily_unarchived(thread) as active_thread:
            with contextlib.suppress(discord.NotFound):
                marker = await active_thread.fetch_message(schedule.marker_message_id)
                await active_thread.delete_messages(
                    [marker],
                    reason="Weekly thread cleanup disabled",
                )
        await self._database.delete_thread_cleanup(thread.id)
        return True

    async def _run(self) -> None:
        await self._client.wait_until_ready()
        while not self._closed:
            try:
                await self._run_due_cleanups()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Thread cleanup worker iteration failed")
            await asyncio.sleep(self._check_interval_seconds)

    async def _run_due_cleanups(self) -> None:
        now = int(time.time())
        for schedule in await self._database.list_due_thread_cleanups(now=now):
            await self._run_scheduled_cleanup(schedule, now=now)

    async def _run_scheduled_cleanup(
        self,
        schedule: ThreadCleanupSchedule,
        *,
        now: int,
    ) -> None:
        try:
            thread = await self._resolve_thread(schedule.thread_id)
        except (discord.NotFound, ThreadCleanupError):
            logger.info(
                "Removing weekly cleanup schedule for missing thread %s",
                schedule.thread_id,
            )
            await self._database.delete_thread_cleanup(schedule.thread_id)
            return
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning(
                "Could not fetch scheduled cleanup thread %s: %s",
                schedule.thread_id,
                exc,
            )
            await self._database.reschedule_thread_cleanup(
                schedule.thread_id,
                next_cleanup_at=now + FAILURE_RETRY_SECONDS,
            )
            return

        next_cleanup_at = next_weekly_cleanup(schedule.next_cleanup_at, now)
        try:
            async with self._temporarily_unarchived(thread) as active_thread:
                marker = await self._fetch_message_or_none(
                    active_thread,
                    schedule.marker_message_id,
                )
                protected_ids = {marker.id} if marker is not None else set()
                result = await self._wipe_unarchived(
                    active_thread,
                    protected_ids=protected_ids,
                )

                if marker is None:
                    marker = await active_thread.send(
                        marker_content(next_cleanup_at),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                else:
                    await marker.edit(
                        content=marker_content(next_cleanup_at),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )

            await self._database.upsert_thread_cleanup(
                thread_id=thread.id,
                guild_id=thread.guild.id,
                marker_message_id=marker.id,
                enabled_by_user_id=schedule.enabled_by_user_id,
                next_cleanup_at=next_cleanup_at,
            )
            logger.info(
                "Weekly cleanup deleted %s messages from thread %s; next run at %s",
                result.deleted_messages,
                thread.id,
                next_cleanup_at,
            )
        except (ThreadCleanupError, discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("Scheduled cleanup failed for thread %s: %s", thread.id, exc)
            await self._database.reschedule_thread_cleanup(
                thread.id,
                next_cleanup_at=now + FAILURE_RETRY_SECONDS,
            )

    async def _resolve_thread(self, thread_id: int) -> discord.Thread:
        channel = self._client.get_channel(thread_id)
        if channel is None:
            channel = await self._client.fetch_channel(thread_id)
        if not isinstance(channel, discord.Thread):
            raise ThreadCleanupError(f"Discord channel {thread_id} is not a thread")
        return channel

    @staticmethod
    async def _fetch_message_or_none(
        thread: discord.Thread,
        message_id: int,
    ) -> discord.Message | None:
        try:
            return await thread.fetch_message(message_id)
        except discord.NotFound:
            return None

    @contextlib.asynccontextmanager
    async def _temporarily_unarchived(
        self,
        thread: discord.Thread,
    ) -> AsyncIterator[discord.Thread]:
        was_archived = thread.archived
        active_thread = thread
        if was_archived:
            active_thread = await thread.edit(
                archived=False,
                reason="Running configured thread cleanup",
            )
        try:
            yield active_thread
        finally:
            if was_archived:
                try:
                    await active_thread.edit(
                        archived=True,
                        reason="Restoring thread state after configured cleanup",
                    )
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception("Could not re-archive thread %s after cleanup", thread.id)

    async def _wipe_unarchived(
        self,
        thread: discord.Thread,
        *,
        protected_ids: set[int],
    ) -> WipeResult:
        first_message = await self._first_message(thread)
        protected_ids.add(first_message.id)

        messages_to_delete = [
            message
            async for message in thread.history(limit=None, oldest_first=True)
            if message.id not in protected_ids
        ]
        await self._delete_messages(thread, messages_to_delete)
        return WipeResult(
            deleted_messages=len(messages_to_delete),
            first_message_id=first_message.id,
        )

    @staticmethod
    async def _first_message(thread: discord.Thread) -> discord.Message:
        try:
            return await thread.fetch_message(thread.id)
        except discord.NotFound:
            async for message in thread.history(limit=1, oldest_first=True):
                return message
        raise ThreadCleanupError("The thread has no message that can be preserved")

    @staticmethod
    async def _delete_messages(
        thread: discord.Thread,
        messages: list[discord.Message],
    ) -> None:
        cutoff = discord.utils.utcnow() - _BULK_DELETE_CUTOFF
        old_messages = [message for message in messages if message.created_at <= cutoff]
        recent_messages = [message for message in messages if message.created_at > cutoff]

        for message in old_messages:
            with contextlib.suppress(discord.NotFound):
                await thread.delete_messages([message], reason="Thread cleanup")

        for start in range(0, len(recent_messages), 100):
            batch = recent_messages[start : start + 100]
            if len(batch) == 1:
                with contextlib.suppress(discord.NotFound):
                    await thread.delete_messages(batch, reason="Thread cleanup")
            elif batch:
                await thread.delete_messages(batch, reason="Thread cleanup")
