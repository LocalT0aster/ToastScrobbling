from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, replace

import discord
from discord.ext import commands

from .account_link import LastFmLinkService
from .commands import LastFmCommands, LastFmConfirmView
from .config import Settings
from .crypto import SessionCipher
from .db import Database
from .domain import ControlAction, PlaybackControl, TrackStarted
from .lastfm import LastFmClient
from .net import redact_url
from .parsers import MessageSnapshot, MusicMessageParser
from .playback import PlaybackManager
from .thread_cleanup import ThreadCleanupService
from .thread_commands import ThreadCommands
from .worker import ScrobbleWorker

logger = logging.getLogger(__name__)


def _log_task_exit(name: str) -> Callable[[asyncio.Task[None]], None]:
    """Build a done-callback that surfaces an unexpected worker-task exit."""

    def _callback(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Background task %s crashed: %r", name, exc)
        else:
            logger.error("Background task %s exited unexpectedly", name)

    return _callback


class ScrobblerBot(commands.Bot):
    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        intents.voice_states = True

        member_cache_flags = discord.MemberCacheFlags.none()
        member_cache_flags.voice = True

        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            member_cache_flags=member_cache_flags,
        )
        self.settings = settings
        self.database = Database(settings.database_path)
        self.lastfm = LastFmClient(
            settings.lastfm_api_key,
            settings.lastfm_api_secret,
            socks_proxy_url=settings.socks_proxy_url,
        )
        self.cipher = SessionCipher(settings.encryption_key)
        self.lastfm_link = LastFmLinkService(
            self.database,
            self.lastfm,
            self.cipher,
            auth_token_ttl_seconds=settings.auth_token_ttl_seconds,
        )
        self.parser = MusicMessageParser()
        self._latest_music_event: dict[tuple[int, int], float] = {}
        self._summary_task: asyncio.Task[None] | None = None
        self.playback = PlaybackManager(self.database, tick_seconds=settings.track_tick_seconds)
        self.thread_cleanup = ThreadCleanupService(
            self,
            self.database,
            check_interval_seconds=settings.thread_cleanup_check_seconds,
        )
        self.scrobble_worker = ScrobbleWorker(
            self.database,
            self.lastfm,
            self.cipher,
            interval_seconds=settings.scrobble_worker_seconds,
        )

    async def setup_hook(self) -> None:
        if self.settings.socks_proxy_url:
            logger.info(
                "Routing Discord/Last.fm outbound through SOCKS proxy %s",
                redact_url(self.settings.socks_proxy_url),
            )
        await self.database.connect()
        await self.lastfm.start()
        self.add_view(LastFmConfirmView(self.lastfm_link))
        await self.add_cog(LastFmCommands(self.database, self.lastfm_link))
        await self.add_cog(ThreadCommands(self.database, self.thread_cleanup))
        for name, task in (
            ("playback-threshold-worker", self.playback.start()),
            ("lastfm-scrobble-worker", self.scrobble_worker.start()),
            ("thread-cleanup-worker", self.thread_cleanup.start()),
        ):
            if task is not None:
                task.add_done_callback(_log_task_exit(name))

        self._start_pipeline_summary()

        try:
            if self.settings.sync_guild_id is not None:
                guild = discord.Object(id=self.settings.sync_guild_id)
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                logger.info(
                    "Synced %s application commands to development guild %s",
                    len(synced),
                    guild.id,
                )
            else:
                synced = await self.tree.sync()
                logger.info("Synced %s global application commands", len(synced))
        except discord.HTTPException as exc:
            # A command-sync failure (e.g. missing applications.commands scope in
            # the guild) must not take down the scrobbler. Slash commands may be
            # unavailable, but tracking and scrobbling continue.
            logger.warning(
                "Application command sync failed (guild=%s): %s; "
                "slash commands may be unavailable, scrobbling continues.",
                self.settings.sync_guild_id,
                exc,
            )

    async def close(self) -> None:
        if self._summary_task is not None:
            self._summary_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._summary_task
            self._summary_task = None
        await self.playback.close()
        await self.scrobble_worker.close()
        await self.thread_cleanup.close()
        await self.lastfm.close()
        await self.database.close()
        await super().close()

    async def on_ready(self) -> None:
        if self.user is not None:
            logger.info("Logged in as %s (%s)", self.user, self.user.id)

    def _start_pipeline_summary(self) -> None:
        if self.settings.pipeline_summary_seconds <= 0:
            return
        if self._summary_task is None:
            self._summary_task = asyncio.create_task(
                self._run_pipeline_summary(), name="pipeline-summary"
            )

    async def _run_pipeline_summary(self) -> None:
        interval = self.settings.pipeline_summary_seconds
        try:
            while not self.is_closed():
                await asyncio.sleep(interval)
                stats = await self.database.scrobble_queue_stats()
                playback = await self.playback.active_state_summary()
                logger.info(
                    "Pipeline: %s track(s), %s listener(s), %s queued this session; "
                    "queue pending=%s processing=%s retry=%s completed=%s dead=%s",
                    playback.active_tracks,
                    playback.listeners,
                    playback.queued_user_ids,
                    stats.pending,
                    stats.processing,
                    stats.retry,
                    stats.completed,
                    stats.dead,
                )
        except asyncio.CancelledError:
            raise

    async def on_message(self, message: discord.Message) -> None:
        await self._handle_music_message(message)

    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        del before
        await self._handle_music_message(after)

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        await self.playback.handle_voice_state_update(member, before, after)

    async def _handle_music_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.id not in self.settings.music_bot_ids:
            return
        if (
            self.settings.music_text_channel_ids
            and message.channel.id not in self.settings.music_text_channel_ids
        ):
            return

        snapshot = MessageSnapshot.from_discord(message)
        event = self.parser.parse(snapshot)
        if event is None:
            if snapshot.embeds:
                logger.warning(
                    "Could not parse embedded music-bot message from bot %s in channel %s "
                    "(%s embed(s)); possible format drift. "
                    "Enable DEBUG_MUSIC_MESSAGES for the raw payload.",
                    message.author.id,
                    message.channel.id,
                    len(snapshot.embeds),
                )
            if self.settings.debug_music_messages:
                logger.info(
                    "Unrecognized configured music-bot message: %s",
                    json.dumps(asdict(snapshot), ensure_ascii=False),
                )
            return

        observed_monotonic = time.monotonic()
        event_key = (message.guild.id, message.author.id)
        self._latest_music_event[event_key] = observed_monotonic

        if isinstance(event, TrackStarted):
            observed_at = int(time.time())
            voice_channel = self._music_bot_voice_channel(message)
            if voice_channel is None:
                logger.warning(
                    "Track start from bot %s in guild %s, but the bot is not in a voice channel; "
                    "no listeners will be tracked.",
                    message.author.id,
                    message.guild.id,
                )
                return

            duration = await self.lastfm.resolve_duration(event.track)
            if self._latest_music_event.get(event_key) != observed_monotonic:
                logger.debug(
                    "Ignored stale metadata lookup for %s — %s",
                    event.track.artist,
                    event.track.title,
                )
                return
            if duration is None:
                logger.warning(
                    "Could not determine duration for %s — %s (parser duration=%s); "
                    "cannot enforce the 50%% rule. If Last.fm is unreachable, set SOCKS_PROXY_URL.",
                    event.track.artist,
                    event.track.title,
                    event.track.duration_seconds,
                )
                return
            track = replace(event.track, duration_seconds=duration)
            await self.playback.start_track(
                guild=message.guild,
                voice_channel=voice_channel,
                music_bot_id=message.author.id,
                source_message_id=event.source_message_id,
                track=track,
                observed_monotonic=observed_monotonic,
                observed_at=observed_at,
            )
            return

        if not isinstance(event, PlaybackControl):
            return
        if event.action is ControlAction.PAUSE:
            await self.playback.control_pause(message.guild.id, music_bot_id=message.author.id)
        elif event.action is ControlAction.RESUME:
            await self.playback.control_resume(message.guild, music_bot_id=message.author.id)
        else:
            await self.playback.control_stop(
                message.guild.id,
                music_bot_id=message.author.id,
                reason=event.action.value,
            )

    @staticmethod
    def _music_bot_voice_channel(
        message: discord.Message,
    ) -> discord.VoiceChannel | discord.StageChannel | None:
        member = message.author if isinstance(message.author, discord.Member) else None
        if member is None and message.guild is not None:
            member = message.guild.get_member(message.author.id)
        if member is None or member.voice is None:
            return None
        channel = member.voice.channel
        if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            return channel
        return None
