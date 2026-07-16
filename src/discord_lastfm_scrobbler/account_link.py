from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from .crypto import SessionCipher
from .db import Database
from .lastfm import LastFmClient, LastFmError


class NoPendingLastFmLinkError(RuntimeError):
    """Raised when a user tries to confirm without an active link request."""


@dataclass(frozen=True, slots=True)
class LastFmLinkRequest:
    authorization_url: str
    expires_at: int


class LastFmLinkService:
    def __init__(
        self,
        database: Database,
        lastfm: LastFmClient,
        cipher: SessionCipher,
        *,
        auth_token_ttl_seconds: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._database = database
        self._lastfm = lastfm
        self._cipher = cipher
        self._auth_token_ttl_seconds = auth_token_ttl_seconds
        self._clock = clock

    async def begin(self, user_id: int) -> LastFmLinkRequest:
        token = await self._lastfm.get_token()
        expires_at = int(self._clock()) + self._auth_token_ttl_seconds
        await self._database.store_pending_link(user_id, token, expires_at)
        return LastFmLinkRequest(
            authorization_url=self._lastfm.authorization_url(token),
            expires_at=expires_at,
        )

    async def confirm(self, user_id: int) -> str:
        pending = await self._database.get_pending_link(user_id)
        if pending is None:
            raise NoPendingLastFmLinkError

        try:
            username, session_key = await self._lastfm.get_session(pending.token)
        except LastFmError as exc:
            if exc.code == 15:
                await self._database.delete_pending_link(user_id)
            raise

        encrypted_key = self._cipher.encrypt(session_key)
        await self._database.upsert_account(user_id, username, encrypted_key)
        await self._database.delete_pending_link(user_id)
        return username

    async def cancel(self, user_id: int) -> None:
        await self._database.delete_pending_link(user_id)
