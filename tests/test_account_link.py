from __future__ import annotations

import time
from pathlib import Path
from typing import cast

import pytest
from cryptography.fernet import Fernet

from discord_lastfm_scrobbler.account_link import (
    LastFmLinkService,
    NoPendingLastFmLinkError,
)
from discord_lastfm_scrobbler.crypto import SessionCipher
from discord_lastfm_scrobbler.db import Database
from discord_lastfm_scrobbler.lastfm import LastFmClient, LastFmError


class FakeLastFmClient:
    def __init__(self) -> None:
        self.token = "temporary-token"
        self.username = "listener"
        self.session_key = "lastfm-session-key"
        self.session_error: LastFmError | None = None

    async def get_token(self) -> str:
        return self.token

    def authorization_url(self, token: str) -> str:
        return f"https://last.fm/authorize/{token}"

    async def get_session(self, token: str) -> tuple[str, str]:
        assert token == self.token
        if self.session_error is not None:
            raise self.session_error
        return self.username, self.session_key


@pytest.mark.asyncio
async def test_lastfm_setup_stores_pending_token_and_confirmation_links_account(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "test.sqlite3")
    await database.connect()
    try:
        fake_lastfm = FakeLastFmClient()
        cipher = SessionCipher(Fernet.generate_key().decode("ascii"))
        now = int(time.time())
        service = LastFmLinkService(
            database,
            cast(LastFmClient, fake_lastfm),
            cipher,
            auth_token_ttl_seconds=3_600,
            clock=lambda: float(now),
        )

        request = await service.begin(123)

        assert request.authorization_url.endswith(fake_lastfm.token)
        assert request.expires_at == now + 3_600
        pending = await database.get_pending_link(123)
        assert pending is not None
        assert pending.token == fake_lastfm.token

        username = await service.confirm(123)

        assert username == fake_lastfm.username
        account = await database.get_account(123)
        assert account is not None
        assert account.username == fake_lastfm.username
        assert cipher.decrypt(account.encrypted_session_key) == fake_lastfm.session_key
        assert await database.get_pending_link(123) is None
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_lastfm_confirmation_requires_active_setup(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.sqlite3")
    await database.connect()
    try:
        service = LastFmLinkService(
            database,
            cast(LastFmClient, FakeLastFmClient()),
            SessionCipher(Fernet.generate_key().decode("ascii")),
            auth_token_ttl_seconds=3_600,
        )

        with pytest.raises(NoPendingLastFmLinkError):
            await service.confirm(123)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_expired_lastfm_token_is_removed(tmp_path: Path) -> None:
    database = Database(tmp_path / "test.sqlite3")
    await database.connect()
    try:
        fake_lastfm = FakeLastFmClient()
        fake_lastfm.session_error = LastFmError("expired", code=15)
        service = LastFmLinkService(
            database,
            cast(LastFmClient, fake_lastfm),
            SessionCipher(Fernet.generate_key().decode("ascii")),
            auth_token_ttl_seconds=3_600,
        )
        await service.begin(123)

        with pytest.raises(LastFmError, match="expired"):
            await service.confirm(123)

        assert await database.get_pending_link(123) is None
    finally:
        await database.close()
