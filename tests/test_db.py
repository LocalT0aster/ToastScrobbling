from pathlib import Path

import pytest

from discord_lastfm_scrobbler.db import Database


@pytest.mark.asyncio
async def test_scrobble_queue_is_idempotent(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.sqlite3")
    await database.connect()
    try:
        kwargs = {
            "unique_key": "playback:user",
            "discord_user_id": 1,
            "guild_id": 2,
            "voice_channel_id": 3,
            "artist": "Artist",
            "title": "Track",
            "album": None,
            "duration_seconds": 200,
            "started_at": 1000,
        }
        assert await database.enqueue_scrobble(**kwargs)
        assert not await database.enqueue_scrobble(**kwargs)

        claimed = await database.claim_due_scrobbles()
        assert len(claimed) == 1
        assert claimed[0].artist == "Artist"
        assert claimed[0].title == "Track"
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_thread_cleanup_schedule_persists_and_becomes_due(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.sqlite3")
    await database.connect()
    try:
        await database.upsert_thread_cleanup(
            thread_id=11,
            guild_id=22,
            marker_message_id=33,
            enabled_by_user_id=44,
            next_cleanup_at=1_000,
        )

        schedule = await database.get_thread_cleanup(11)
        assert schedule is not None
        assert schedule.marker_message_id == 33
        assert await database.list_due_thread_cleanups(now=999) == []
        assert await database.list_due_thread_cleanups(now=1_000) == [schedule]

        await database.reschedule_thread_cleanup(11, next_cleanup_at=2_000)
        rescheduled = await database.get_thread_cleanup(11)
        assert rescheduled is not None
        assert rescheduled.next_cleanup_at == 2_000

        assert await database.delete_thread_cleanup(11)
        assert not await database.delete_thread_cleanup(11)
    finally:
        await database.close()
