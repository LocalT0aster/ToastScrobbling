from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass, field, replace

import discord

from .db import Database
from .domain import ListenerProgress, Track
from .models import PlaybackSummary

logger = logging.getLogger(__name__)

VoiceLikeChannel = discord.VoiceChannel | discord.StageChannel


@dataclass(slots=True)
class Playback:
    playback_id: str
    guild_id: int
    voice_channel_id: int
    music_bot_id: int
    source_message_id: int
    track: Track
    started_monotonic: float
    started_at: int
    is_playing: bool = True
    listeners: dict[int, ListenerProgress] = field(default_factory=dict)
    queued_user_ids: set[int] = field(default_factory=set)

    @property
    def threshold_seconds(self) -> float:
        if self.track.duration_seconds is None:
            raise RuntimeError("Playback duration is required")
        return self.track.duration_seconds / 2.0


class PlaybackManager:
    def __init__(self, database: Database, *, tick_seconds: float) -> None:
        self._database = database
        self._tick_seconds = tick_seconds
        self._playbacks: dict[int, Playback] = {}
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def start(self) -> asyncio.Task[None] | None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="playback-threshold-worker")
        return self._task

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def start_track(
        self,
        *,
        guild: discord.Guild,
        voice_channel: VoiceLikeChannel,
        music_bot_id: int,
        source_message_id: int,
        track: Track,
        observed_monotonic: float,
        observed_at: int,
    ) -> None:
        if track.duration_seconds is None or track.duration_seconds <= 0:
            raise ValueError("A positive track duration is required")

        async with self._lock:
            existing = self._playbacks.get(guild.id)
            if existing is not None and existing.started_monotonic > observed_monotonic:
                logger.debug(
                    "Ignored stale track event for guild %s: %s — %s",
                    guild.id,
                    track.artist,
                    track.title,
                )
                return
            if (
                existing is not None
                and existing.music_bot_id == music_bot_id
                and existing.source_message_id == source_message_id
                and existing.track.identity == track.identity
            ):
                existing.track = replace(
                    existing.track,
                    duration_seconds=track.duration_seconds,
                    album=track.album or existing.track.album,
                    source_url=track.source_url or existing.track.source_url,
                )
                return

            if existing is not None:
                await self._evaluate_locked(existing, observed_monotonic)

            playback = Playback(
                playback_id=uuid.uuid4().hex,
                guild_id=guild.id,
                voice_channel_id=voice_channel.id,
                music_bot_id=music_bot_id,
                source_message_id=source_message_id,
                track=track,
                started_monotonic=observed_monotonic,
                started_at=observed_at,
            )
            for member in voice_channel.members:
                if member.bot:
                    continue
                progress = ListenerProgress()
                progress.set_active(
                    self._is_listening(member.voice, voice_channel.id), observed_monotonic
                )
                playback.listeners[member.id] = progress

            self._playbacks[guild.id] = playback
            logger.info(
                "Tracking %s — %s in guild %s / voice channel %s (%ss)",
                track.artist,
                track.title,
                guild.id,
                voice_channel.id,
                track.duration_seconds,
            )

    async def control_pause(self, guild_id: int, *, music_bot_id: int) -> None:
        now = time.monotonic()
        async with self._lock:
            playback = self._playbacks.get(guild_id)
            if playback is None or playback.music_bot_id != music_bot_id or not playback.is_playing:
                logger.debug(
                    "Pause ignored: no active playback for guild %s / bot %s",
                    guild_id,
                    music_bot_id,
                )
                return
            await self._evaluate_locked(playback, now)
            for progress in playback.listeners.values():
                progress.deactivate(now)
            playback.is_playing = False
            logger.info("Paused playback tracking in guild %s", guild_id)

    async def control_resume(self, guild: discord.Guild, *, music_bot_id: int) -> None:
        now = time.monotonic()
        async with self._lock:
            playback = self._playbacks.get(guild.id)
            if playback is None or playback.music_bot_id != music_bot_id or playback.is_playing:
                logger.debug(
                    "Resume ignored: no paused playback for guild %s / bot %s",
                    guild.id,
                    music_bot_id,
                )
                return
            channel = guild.get_channel(playback.voice_channel_id)
            if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                logger.debug(
                    "Resume dropped playback in guild %s: voice channel %s is gone",
                    guild.id,
                    playback.voice_channel_id,
                )
                self._playbacks.pop(guild.id, None)
                return
            playback.is_playing = True
            for member in channel.members:
                if member.bot:
                    continue
                progress = playback.listeners.setdefault(member.id, ListenerProgress())
                progress.set_active(self._is_listening(member.voice, channel.id), now)
            logger.info("Resumed playback tracking in guild %s", guild.id)

    async def control_stop(self, guild_id: int, *, music_bot_id: int, reason: str) -> None:
        now = time.monotonic()
        async with self._lock:
            playback = self._playbacks.get(guild_id)
            if playback is None or playback.music_bot_id != music_bot_id:
                logger.debug(
                    "Stop ignored: no tracked playback for guild %s / bot %s (%s)",
                    guild_id,
                    music_bot_id,
                    reason,
                )
                return
            self._playbacks.pop(guild_id, None)
            await self._evaluate_locked(playback, now)
            for progress in playback.listeners.values():
                progress.deactivate(now)
            logger.info(
                "Stopped playback tracking in guild %s (%s); queued %s scrobbles",
                guild_id,
                reason,
                len(playback.queued_user_ids),
            )

    async def handle_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        now = time.monotonic()
        async with self._lock:
            playback = self._playbacks.get(member.guild.id)
            if playback is None:
                return

            if member.id == playback.music_bot_id:
                before_channel_id = before.channel.id if before.channel else None
                after_channel_id = after.channel.id if after.channel else None
                if (
                    before_channel_id == playback.voice_channel_id
                    and after_channel_id != playback.voice_channel_id
                ):
                    await self._evaluate_locked(playback, now)
                    self._playbacks.pop(member.guild.id, None)
                    logger.info("Music bot left tracked voice channel in guild %s", member.guild.id)
                return

            if member.bot:
                return

            progress = playback.listeners.setdefault(member.id, ListenerProgress())
            was_listening = playback.is_playing and self._is_listening(
                before, playback.voice_channel_id
            )
            is_listening = playback.is_playing and self._is_listening(
                after, playback.voice_channel_id
            )

            if was_listening and not is_listening:
                progress.deactivate(now)
            elif not was_listening and is_listening:
                progress.set_active(True, now)
            elif is_listening:
                progress.set_active(True, now)

            await self._evaluate_locked(playback, now)

    async def _run(self) -> None:
        while not self._closed:
            try:
                await asyncio.sleep(self._tick_seconds)
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Playback threshold worker failed")

    async def _tick(self) -> None:
        now = time.monotonic()
        async with self._lock:
            expired_guilds: list[int] = []
            for guild_id, playback in self._playbacks.items():
                await self._evaluate_locked(playback, now)
                duration = playback.track.duration_seconds
                if duration is not None and now - playback.started_monotonic > duration + 30:
                    expired_guilds.append(guild_id)
            for guild_id in expired_guilds:
                self._playbacks.pop(guild_id, None)
                logger.info("Expired stale playback state in guild %s", guild_id)

    async def _evaluate_locked(self, playback: Playback, now: float) -> None:
        eligible = {
            user_id
            for user_id, progress in playback.listeners.items()
            if user_id not in playback.queued_user_ids
            and progress.listened_seconds(now) >= playback.threshold_seconds
        }
        if not eligible:
            return

        linked = await self._database.get_linked_user_ids(eligible)
        for user_id in linked:
            inserted = await self._database.enqueue_scrobble(
                unique_key=f"{playback.playback_id}:{user_id}",
                discord_user_id=user_id,
                guild_id=playback.guild_id,
                voice_channel_id=playback.voice_channel_id,
                artist=playback.track.artist,
                title=playback.track.title,
                album=playback.track.album,
                duration_seconds=playback.track.duration_seconds or 0,
                started_at=playback.started_at,
            )
            if inserted:
                logger.info(
                    "Queued Last.fm scrobble for Discord user %s: %s — %s",
                    user_id,
                    playback.track.artist,
                    playback.track.title,
                )
            playback.queued_user_ids.add(user_id)

    async def active_state_summary(self) -> PlaybackSummary:
        async with self._lock:
            playbacks = self._playbacks.values()
            return PlaybackSummary(
                active_tracks=len(self._playbacks),
                listeners=sum(len(playback.listeners) for playback in playbacks),
                queued_user_ids=sum(len(playback.queued_user_ids) for playback in playbacks),
            )

    @staticmethod
    def _is_listening(voice_state: discord.VoiceState | None, channel_id: int) -> bool:
        if voice_state is None or voice_state.channel is None:
            return False
        return (
            voice_state.channel.id == channel_id
            and not voice_state.self_deaf
            and not voice_state.deaf
        )
