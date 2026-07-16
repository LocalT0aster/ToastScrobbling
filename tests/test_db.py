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
