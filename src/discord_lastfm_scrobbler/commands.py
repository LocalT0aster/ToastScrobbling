from __future__ import annotations

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from .crypto import SessionCipher
from .db import Database
from .lastfm import LastFmClient, LastFmError

logger = logging.getLogger(__name__)


class LastFmCommands(
    commands.GroupCog,
    group_name="lastfm",
    group_description="Link and manage your Last.fm scrobbling account.",
):
    def __init__(
        self,
        database: Database,
        lastfm: LastFmClient,
        cipher: SessionCipher,
        *,
        auth_token_ttl_seconds: int,
    ) -> None:
        self._database = database
        self._lastfm = lastfm
        self._cipher = cipher
        self._auth_token_ttl_seconds = auth_token_ttl_seconds

    @app_commands.command(name="link", description="Start linking your Last.fm account.")
    async def link(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            token = await self._lastfm.get_token()
        except LastFmError as exc:
            logger.exception("Could not create Last.fm authorization token")
            await interaction.followup.send(
                f"Last.fm could not start account linking: `{exc}`", ephemeral=True
            )
            return

        expires_at = int(time.time()) + self._auth_token_ttl_seconds
        await self._database.store_pending_link(interaction.user.id, token, expires_at)

        view = discord.ui.View(timeout=None)
        view.add_item(
            discord.ui.Button(
                label="Authorize on Last.fm",
                style=discord.ButtonStyle.link,
                url=self._lastfm.authorization_url(token),
            )
        )
        await interaction.followup.send(
            "Open Last.fm and approve access, then run `/lastfm confirm`. "
            "The bot never receives your Last.fm password.",
            view=view,
            ephemeral=True,
        )

    @app_commands.command(
        name="confirm", description="Finish linking after authorizing on Last.fm."
    )
    async def confirm(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        pending = await self._database.get_pending_link(interaction.user.id)
        if pending is None:
            await interaction.followup.send(
                "No active link request was found. Run `/lastfm link` first.", ephemeral=True
            )
            return

        try:
            username, session_key = await self._lastfm.get_session(pending.token)
        except LastFmError as exc:
            if exc.code == 14:
                message = "Last.fm has not authorized this request yet. Use the link first."
            elif exc.code == 15:
                message = "The Last.fm authorization token expired. Run `/lastfm link` again."
                await self._database.delete_pending_link(interaction.user.id)
            else:
                message = f"Last.fm could not finish account linking: `{exc}`"
            await interaction.followup.send(message, ephemeral=True)
            return

        encrypted_key = self._cipher.encrypt(session_key)
        await self._database.upsert_account(interaction.user.id, username, encrypted_key)
        await self._database.delete_pending_link(interaction.user.id)
        await interaction.followup.send(
            "Linked your Discord account to Last.fm user "
            f"**{discord.utils.escape_markdown(username)}**.",
            ephemeral=True,
        )

    @app_commands.command(name="status", description="Show your linked Last.fm account.")
    async def status(self, interaction: discord.Interaction) -> None:
        account = await self._database.get_account(interaction.user.id)
        if account is None:
            await interaction.response.send_message(
                "You have not linked a Last.fm account. Run `/lastfm link`.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"Linked to Last.fm user **{discord.utils.escape_markdown(account.username)}**.",
            ephemeral=True,
        )

    @app_commands.command(name="unlink", description="Remove your linked Last.fm account.")
    async def unlink(self, interaction: discord.Interaction) -> None:
        removed = await self._database.delete_account(interaction.user.id)
        message = (
            "Your Last.fm account was unlinked."
            if removed
            else "You did not have a linked Last.fm account."
        )
        await interaction.response.send_message(message, ephemeral=True)
