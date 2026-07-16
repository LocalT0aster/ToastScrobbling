from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from .db import Database
from .thread_cleanup import ThreadCleanupError, ThreadCleanupService

logger = logging.getLogger(__name__)


@app_commands.guild_only()
@app_commands.default_permissions(manage_messages=True)
class ThreadCommands(
    commands.GroupCog,
    group_name="thread",
    group_description="Manage cleanup for the current Discord thread.",
):
    def __init__(self, database: Database, cleanup: ThreadCleanupService) -> None:
        self._database = database
        self._cleanup = cleanup

    @app_commands.command(
        name="wipe",
        description="Delete every message except the first and any active cleanup marker.",
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.checks.bot_has_permissions(
        manage_messages=True,
        read_message_history=True,
    )
    async def wipe(self, interaction: discord.Interaction) -> None:
        thread = await self._require_thread(interaction)
        if thread is None:
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self._cleanup.wipe_thread(
            thread,
            preserve_scheduled_marker=True,
        )
        await interaction.followup.send(
            f"Deleted **{result.deleted_messages}** messages. "
            "The first message and active weekly marker were kept.",
            ephemeral=True,
        )

    @app_commands.command(
        name="weekly-enable",
        description="Wipe now, add a marker, and repeat the cleanup every seven days.",
    )
    @app_commands.checks.has_permissions(manage_messages=True, manage_threads=True)
    @app_commands.checks.bot_has_permissions(
        manage_messages=True,
        manage_threads=True,
        read_message_history=True,
        send_messages_in_threads=True,
    )
    async def weekly_enable(self, interaction: discord.Interaction) -> None:
        thread = await self._require_thread(interaction)
        if thread is None:
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self._cleanup.enable_weekly(
            thread,
            enabled_by_user_id=interaction.user.id,
        )
        await interaction.followup.send(
            f"Weekly cleanup enabled. Deleted **{result.deleted_messages}** existing messages "
            f"and created the marker. Next cleanup: <t:{result.next_cleanup_at}:F>.",
            ephemeral=True,
        )

    @app_commands.command(
        name="weekly-disable",
        description="Disable weekly cleanup and remove its marker.",
    )
    @app_commands.checks.has_permissions(manage_messages=True, manage_threads=True)
    @app_commands.checks.bot_has_permissions(
        manage_messages=True,
        manage_threads=True,
        read_message_history=True,
    )
    async def weekly_disable(self, interaction: discord.Interaction) -> None:
        thread = await self._require_thread(interaction)
        if thread is None:
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        disabled = await self._cleanup.disable_weekly(thread)
        message = (
            "Weekly cleanup was disabled and its marker was removed."
            if disabled
            else "Weekly cleanup was not enabled for this thread."
        )
        await interaction.followup.send(message, ephemeral=True)

    @app_commands.command(
        name="weekly-status",
        description="Show the weekly cleanup status for this thread.",
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    async def weekly_status(self, interaction: discord.Interaction) -> None:
        thread = await self._require_thread(interaction)
        if thread is None:
            return

        schedule = await self._database.get_thread_cleanup(thread.id)
        if schedule is None:
            await interaction.response.send_message(
                "Weekly cleanup is disabled for this thread.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "Weekly cleanup is enabled. "
            f"Next cleanup: <t:{schedule.next_cleanup_at}:F> "
            f"(<t:{schedule.next_cleanup_at}:R>).",
            ephemeral=True,
        )

    @staticmethod
    async def _require_thread(
        interaction: discord.Interaction,
    ) -> discord.Thread | None:
        if isinstance(interaction.channel, discord.Thread):
            return interaction.channel
        await interaction.response.send_message(
            "This command can only be used inside a Discord thread.",
            ephemeral=True,
        )
        return None

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            message = "You need Manage Messages and, for weekly cleanup, Manage Threads."
        elif isinstance(error, app_commands.BotMissingPermissions):
            missing = ", ".join(
                permission.replace("_", " ") for permission in error.missing_permissions
            )
            message = f"The bot is missing required permissions: {missing}."
        elif isinstance(error, app_commands.CommandInvokeError) and isinstance(
            error.original,
            (ThreadCleanupError, discord.Forbidden, discord.HTTPException),
        ):
            logger.warning("Thread cleanup command failed: %s", error.original)
            message = f"Thread cleanup failed: `{error.original}`"
        else:
            logger.exception("Unhandled thread command error", exc_info=error)
            message = "Thread cleanup failed unexpectedly. Check the bot logs."

        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
