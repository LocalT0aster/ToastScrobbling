from __future__ import annotations

import hashlib
import logging
from typing import Any, cast
from urllib.parse import urlencode

import aiohttp

from .domain import Track
from .net import build_socks_connector

logger = logging.getLogger(__name__)

_LASTFM_API_URL = "https://ws.audioscrobbler.com/2.0/"
_LASTFM_AUTH_URL = "https://www.last.fm/api/auth/"
_RETRYABLE_ERROR_CODES = {11, 16, 29}


class LastFmError(RuntimeError):
    def __init__(self, message: str, *, code: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class LastFmIgnoredError(LastFmError):
    pass


class LastFmClient:
    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        socks_proxy_url: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._api_secret = api_secret
        self._socks_proxy_url = socks_proxy_url
        self._session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=20)
            connector = build_socks_connector(self._socks_proxy_url)
            self._session = aiohttp.ClientSession(timeout=timeout, connector=connector)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def api_key(self) -> str:
        return self._api_key

    def authorization_url(self, token: str) -> str:
        return f"{_LASTFM_AUTH_URL}?{urlencode({'api_key': self._api_key, 'token': token})}"

    async def get_token(self) -> str:
        payload = await self._request("auth.getToken", {}, signed=True, write=False)
        token = payload.get("token")
        if not isinstance(token, str) or not token:
            raise LastFmError("Last.fm returned no authentication token")
        return token

    async def get_session(self, token: str) -> tuple[str, str]:
        payload = await self._request("auth.getSession", {"token": token}, signed=True, write=False)
        session = payload.get("session")
        if not isinstance(session, dict):
            raise LastFmError("Last.fm returned no session")
        username = session.get("name")
        session_key = session.get("key")
        if not isinstance(username, str) or not isinstance(session_key, str):
            raise LastFmError("Last.fm returned an incomplete session")
        return username, session_key

    async def resolve_duration(self, track: Track) -> int | None:
        if track.duration_seconds is not None and track.duration_seconds > 0:
            return track.duration_seconds
        try:
            payload = await self._request(
                "track.getInfo",
                {"artist": track.artist, "track": track.title, "autocorrect": "1"},
                signed=False,
                write=False,
            )
        except LastFmError as exc:
            logger.warning(
                "Last.fm track.getInfo failed for %s — %s: %s (retryable=%s)",
                track.artist,
                track.title,
                exc,
                exc.retryable,
            )
            return None

        track_data = payload.get("track")
        if not isinstance(track_data, dict):
            return None
        duration = track_data.get("duration")
        try:
            duration_ms = int(cast(str | int, duration))
        except (TypeError, ValueError):
            return None
        duration_seconds = duration_ms // 1000
        return duration_seconds if duration_seconds > 0 else None

    async def scrobble(
        self,
        *,
        session_key: str,
        artist: str,
        title: str,
        album: str | None,
        duration_seconds: int,
        started_at: int,
    ) -> None:
        params: dict[str, str] = {
            "artist": artist,
            "track": title,
            "timestamp": str(started_at),
            "duration": str(duration_seconds),
            "chosenByUser": "0",
        }
        if album:
            params["album"] = album

        payload = await self._request(
            "track.scrobble",
            params,
            signed=True,
            write=True,
            session_key=session_key,
        )
        scrobbles = payload.get("scrobbles")
        if not isinstance(scrobbles, dict):
            raise LastFmError("Last.fm returned an invalid scrobble response")
        scrobble = scrobbles.get("scrobble")
        if isinstance(scrobble, list):
            scrobble = scrobble[0] if scrobble else None
        if not isinstance(scrobble, dict):
            raise LastFmError("Last.fm returned no scrobble result")
        ignored = scrobble.get("ignoredMessage")
        if isinstance(ignored, dict):
            code_raw = ignored.get("code", "0")
            try:
                ignored_code = int(cast(str | int, code_raw))
            except (TypeError, ValueError):
                ignored_code = -1
            if ignored_code != 0:
                message = str(ignored.get("#text") or "Last.fm ignored the scrobble")
                raise LastFmIgnoredError(message, code=ignored_code)

    def build_signature(self, params: dict[str, str]) -> str:
        signature_input = "".join(f"{key}{params[key]}" for key in sorted(params))
        signature_input += self._api_secret
        return hashlib.md5(signature_input.encode("utf-8"), usedforsecurity=False).hexdigest()

    async def _request(
        self,
        method: str,
        params: dict[str, str],
        *,
        signed: bool,
        write: bool,
        session_key: str | None = None,
    ) -> dict[str, Any]:
        if self._session is None:
            raise RuntimeError("LastFmClient is not started")

        request_params = {"method": method, "api_key": self._api_key, **params}
        if session_key is not None:
            request_params["sk"] = session_key
        if signed:
            request_params["api_sig"] = self.build_signature(request_params)
        request_params["format"] = "json"

        try:
            if write:
                response_context = self._session.post(_LASTFM_API_URL, data=request_params)
            else:
                response_context = self._session.get(_LASTFM_API_URL, params=request_params)
            async with response_context as response:
                if response.status == 429:
                    raise LastFmError("Last.fm rate limit exceeded", code=29, retryable=True)
                if response.status >= 500:
                    raise LastFmError(f"Last.fm HTTP {response.status}", retryable=True)
                if response.status >= 400:
                    raise LastFmError(f"Last.fm HTTP {response.status}")
                payload = cast(dict[str, Any], await response.json(content_type=None))
        except TimeoutError as exc:
            raise LastFmError("Last.fm request timed out", retryable=True) from exc
        except aiohttp.ClientError as exc:
            raise LastFmError(f"Last.fm network error: {exc}", retryable=True) from exc
        except ValueError as exc:
            raise LastFmError("Last.fm returned invalid JSON", retryable=True) from exc

        error_code = payload.get("error")
        if error_code is not None:
            try:
                code = int(cast(str | int, error_code))
            except (TypeError, ValueError):
                code = None
            message = str(payload.get("message") or "Last.fm API error")
            raise LastFmError(
                message,
                code=code,
                retryable=code in _RETRYABLE_ERROR_CODES if code is not None else False,
            )
        return payload
