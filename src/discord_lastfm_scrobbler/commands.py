from __future__ import annotations

import logging
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

from .account_link import LastFmLinkService, NoPendingLastFmLinkError
from .db import Database
from .lastfm import LastFmError

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _ConfirmationMessage:
    content: str
    terminal: bool


async def _confirm_account(
    link_service: LastFmLinkService,
    user_id: int,
) -> _ConfirmationMessage:
    try:
        username = await link_service.confirm(user_id)
    except NoPendingLastFmLinkError:
        logger.debug("Last.fm confirm without a pending link for Discord user %s", user_id)
        return _ConfirmationMessage(
            "No active Last.fm setup was found. Run `/lastfm setup` to start again.",
            terminal=True,
        )
    except LastFmError as exc:
        if exc.code == 14:
            logger.debug("Last.fm auth not yet approved for Discord user %s", user_id)
            return _ConfirmationMessage(
                "Last.fm has not approved this request yet. Authorize using the link above, "
                "then press **Check authorization** again.",
                terminal=False,
            )
        if exc.code == 15:
            logger.info("Last.fm auth token expired for Discord user %s", user_id)
            return _ConfirmationMessage(
                "This Last.fm authorization link expired. Run `/lastfm setup` to create a new one.",
                terminal=True,
            )
        logger.warning("Last.fm confirmation failed for Discord user %s: %s", user_id, exc)
        return _ConfirmationMessage(
            f"Last.fm could not finish account linking: `{exc}`. You can retry this button.",
            terminal=False,
        )

    escaped_username = discord.utils.escape_markdown(username)
    return _ConfirmationMessage(
        f"✅ Linked this Discord account to Last.fm user **{escaped_username}**.",
        terminal=True,
    )


class LastFmConfirmView(discord.ui.View):
    """Persistent DM button used to complete Last.fm authorization."""

    def __init__(self, link_service: LastFmLinkService) -> None:
        super().__init__(timeout=None)
        self._link_service = link_service

    @discord.ui.button(
        label="Check authorization",
        style=discord.ButtonStyle.success,
        custom_id="lastfm:confirm-authorization",
    )
    async def confirm_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button[LastFmConfirmView],
    ) -> None:
        del button
        await interaction.response.defer(thinking=True)
        message = await _confirm_account(self._link_service, interaction.user.id)
        if message.terminal:
            await interaction.edit_original_response(
                content=message.content,
                embed=None,
                view=None,
            )
            return
        await interaction.followup.send(message.content)


class LastFmCommands(
    commands.GroupCog,
    group_name="lastfm",
    group_description="Link and manage your Last.fm scrobbling account.",
):
    def __init__(self, database: Database, link_service: LastFmLinkService) -> None:
        self._database = database
        self._link_service = link_service

    @app_commands.command(
        name="setup",
        description="Send the private Last.fm account setup to your DMs.",
    )
    async def setup(self, interaction: discord.Interaction) -> None:
        await self._send_setup(interaction)

    @app_commands.command(
        name="link",
        description="Send the private Last.fm account setup to your DMs.",
    )
    async def link(self, interaction: discord.Interaction) -> None:
        await self._send_setup(interaction)

    @app_commands.command(
        name="confirm",
        description="Finish a Last.fm setup if the DM button is unavailable.",
    )
    async def confirm(self, interaction: discord.Interaction) -> None:
        ephemeral = interaction.guild is not None
        await interaction.response.defer(ephemeral=ephemeral, thinking=True)
        message = await _confirm_account(self._link_service, interaction.user.id)
        await interaction.followup.send(message.content, ephemeral=ephemeral)

    @app_commands.command(name="status", description="Show your linked Last.fm account.")
    async def status(self, interaction: discord.Interaction) -> None:
        ephemeral = interaction.guild is not None
        account = await self._database.get_account(interaction.user.id)
        if account is None:
            await interaction.response.send_message(
                "You have not linked a Last.fm account. Run `/lastfm setup`.",
                ephemeral=ephemeral,
            )
            return
        await interaction.response.send_message(
            f"Linked to Last.fm user **{discord.utils.escape_markdown(account.username)}**.",
            ephemeral=ephemeral,
        )

    @app_commands.command(name="unlink", description="Remove your linked Last.fm account.")
    async def unlink(self, interaction: discord.Interaction) -> None:
        ephemeral = interaction.guild is not None
        removed = await self._database.delete_account(interaction.user.id)
        message = (
            "Your Last.fm account was unlinked."
            if removed
            else "You did not have a linked Last.fm account."
        )
        await interaction.response.send_message(message, ephemeral=ephemeral)

    async def _send_setup(self, interaction: discord.Interaction) -> None:
        ephemeral = interaction.guild is not None
        await interaction.response.defer(ephemeral=ephemeral, thinking=True)

        try:
            request = await self._link_service.begin(interaction.user.id)
        except LastFmError as exc:
            logger.warning(
                "Could not create Last.fm authorization token for Discord user %s: %s",
                interaction.user.id,
                exc,
            )
            await interaction.followup.send(
                f"Last.fm could not start account linking: `{exc}`",
                ephemeral=ephemeral,
            )
            return

        embed = discord.Embed(
            title="Connect your Last.fm account",
            description=(
                "1. [Authorize the Discord scrobbler on Last.fm]"
                f"({request.authorization_url}).\n"
                "2. Return to this DM and press **Check authorization** below.\n\n"
                f"This request expires <t:{request.expires_at}:R>. The bot never receives "
                "your Last.fm password. Completing this setup replaces any Last.fm account "
                "currently linked to your Discord account."
            ),
        )
        embed.set_footer(text="Only authorize links sent by this bot in your direct messages.")
        view = LastFmConfirmView(self._link_service)

        if interaction.guild is None:
            await interaction.followup.send(embed=embed, view=view)
            return

        try:
            await interaction.user.send(embed=embed, view=view)
        except discord.Forbidden:
            logger.warning(
                "Could not send Last.fm setup DM to %s: Discord forbidden (DMs disabled).",
                interaction.user.id,
            )
            await self._link_service.cancel(interaction.user.id)
            await interaction.followup.send(
                "I could not send you a DM. Enable direct messages from server members, "
                "then run `/lastfm setup` again.",
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            await self._link_service.cancel(interaction.user.id)
            logger.warning("Could not send Last.fm setup DM to %s: %s", interaction.user.id, exc)
            await interaction.followup.send(
                "Discord could not deliver the setup DM. Try `/lastfm setup` again shortly.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            "I sent the Last.fm setup to your DMs.",
            ephemeral=True,
        )
