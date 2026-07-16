from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import discord
import pytest

from discord_lastfm_scrobbler.db import Database
from discord_lastfm_scrobbler.thread_cleanup import (
    WEEK_SECONDS,
    ThreadCleanupService,
    marker_content,
    next_weekly_cleanup,
)


class FakeMessage:
    def __init__(self, message_id: int, *, age: timedelta = timedelta()) -> None:
        self.id = message_id
        self.created_at = discord.utils.utcnow() - age
        self.deleted = False
        self.content = ""

    async def delete(self, *, reason: str | None = None) -> None:
        del reason
        self.deleted = True

    async def edit(self, **kwargs: Any) -> FakeMessage:
        self.content = str(kwargs["content"])
        return self


class FakeThread:
    def __init__(self, messages: list[FakeMessage]) -> None:
        self.id = messages[0].id
        self.guild = SimpleNamespace(id=999)
        self.archived = False
        self.messages = messages
        self.bulk_deleted: list[list[int]] = []

    async def fetch_message(self, message_id: int) -> FakeMessage:
        return next(message for message in self.messages if message.id == message_id)

    def history(self, **kwargs: Any) -> AsyncIterator[FakeMessage]:
        limit = kwargs.get("limit")
        oldest_first = bool(kwargs.get("oldest_first"))
        messages = sorted(self.messages, key=lambda message: message.id, reverse=not oldest_first)
        if limit is not None:
            messages = messages[: int(limit)]

        async def iterator() -> AsyncIterator[FakeMessage]:
            for message in messages:
                if not message.deleted:
                    yield message

        return iterator()

    async def delete_messages(
        self,
        messages: list[FakeMessage],
        *,
        reason: str | None = None,
    ) -> None:
        del reason
        self.bulk_deleted.append([message.id for message in messages])
        for message in messages:
            message.deleted = True

    async def send(self, content: str, **kwargs: Any) -> FakeMessage:
        del kwargs
        marker = FakeMessage(max(message.id for message in self.messages) + 1)
        marker.content = content
        self.messages.append(marker)
        return marker

    async def edit(self, **kwargs: Any) -> FakeThread:
        if "archived" in kwargs:
            self.archived = bool(kwargs["archived"])
        return self


@pytest.mark.asyncio
async def test_manual_wipe_keeps_first_and_scheduled_marker(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.sqlite3")
    await database.connect()
    try:
        first = FakeMessage(1, age=timedelta(days=30))
        marker = FakeMessage(2, age=timedelta(days=20))
        old_message = FakeMessage(3, age=timedelta(days=20))
        recent_a = FakeMessage(4)
        recent_b = FakeMessage(5)
        thread = FakeThread([first, marker, old_message, recent_a, recent_b])
        await database.upsert_thread_cleanup(
            thread_id=thread.id,
            guild_id=thread.guild.id,
            marker_message_id=marker.id,
            enabled_by_user_id=123,
            next_cleanup_at=999,
        )
        cleanup = ThreadCleanupService(
            cast(discord.Client, object()),
            database,
            check_interval_seconds=300,
        )

        result = await cleanup.wipe_thread(
            cast(discord.Thread, thread),
            preserve_scheduled_marker=True,
        )

        assert result.deleted_messages == 3
        assert not first.deleted
        assert not marker.deleted
        assert old_message.deleted
        assert recent_a.deleted
        assert recent_b.deleted
        assert thread.bulk_deleted == [[3], [4, 5]]
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_enable_weekly_makes_marker_second_message(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.sqlite3")
    await database.connect()
    try:
        first = FakeMessage(10, age=timedelta(days=30))
        message_a = FakeMessage(11)
        message_b = FakeMessage(12)
        thread = FakeThread([first, message_a, message_b])
        cleanup = ThreadCleanupService(
            cast(discord.Client, object()),
            database,
            check_interval_seconds=300,
        )

        result = await cleanup.enable_weekly(
            cast(discord.Thread, thread),
            enabled_by_user_id=123,
        )

        remaining = [message for message in thread.messages if not message.deleted]
        assert [message.id for message in remaining] == [first.id, result.marker_message_id]
        assert remaining[1].content == marker_content(result.next_cleanup_at)
        schedule = await database.get_thread_cleanup(thread.id)
        assert schedule is not None
        assert schedule.marker_message_id == result.marker_message_id
    finally:
        await database.close()


def test_next_weekly_cleanup_preserves_weekly_cadence() -> None:
    assert next_weekly_cleanup(1_000, 999) == 1_000
    assert next_weekly_cleanup(1_000, 1_000) == 1_000 + WEEK_SECONDS
    assert next_weekly_cleanup(1_000, 1_000 + WEEK_SECONDS + 1) == 1_000 + 2 * WEEK_SECONDS
