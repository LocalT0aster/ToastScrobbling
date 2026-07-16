from __future__ import annotations

import json
import logging
import time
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
from .parsers import MessageSnapshot, MusicMessageParser
from .playback import PlaybackManager
from .thread_cleanup import ThreadCleanupService
from .thread_commands import ThreadCommands
from .worker import ScrobbleWorker

logger = logging.getLogger(__name__)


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
        self.lastfm = LastFmClient(settings.lastfm_api_key, settings.lastfm_api_secret)
        self.cipher = SessionCipher(settings.encryption_key)
        self.lastfm_link = LastFmLinkService(
            self.database,
            self.lastfm,
            self.cipher,
            auth_token_ttl_seconds=settings.auth_token_ttl_seconds,
        )
        self.parser = MusicMessageParser()
        self._latest_music_event: dict[tuple[int, int], float] = {}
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
        await self.database.connect()
        await self.lastfm.start()
        self.add_view(LastFmConfirmView(self.lastfm_link))
        await self.add_cog(LastFmCommands(self.database, self.lastfm_link))
        await self.add_cog(ThreadCommands(self.database, self.thread_cleanup))
        self.playback.start()
        self.scrobble_worker.start()
        self.thread_cleanup.start()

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

    async def close(self) -> None:
        await self.playback.close()
        await self.scrobble_worker.close()
        await self.thread_cleanup.close()
        await self.lastfm.close()
        await self.database.close()
        await super().close()

    async def on_ready(self) -> None:
        if self.user is not None:
            logger.info("Logged in as %s (%s)", self.user, self.user.id)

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
                logger.debug(
                    "Ignored now-playing message from bot %s because it is not in voice",
                    message.author.id,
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
                    "Could not determine duration for %s — %s; cannot enforce the 50%% rule",
                    event.track.artist,
                    event.track.title,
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
