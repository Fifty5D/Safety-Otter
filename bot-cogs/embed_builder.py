from __future__ import annotations

import logging
from pathlib import Path

import discord
import secret
from discord import app_commands
from discord.ext import commands

from constants.config import LOG_COG_READY

from ._embed_models import (
    DraftValidationError,
    EmbedDraft,
    SourceMessage,
    TemplateStore,
    message_fingerprint,
    parse_message_link,
)
from ._embed_views import (
    EmbedBuilderView,
    has_nummer_role,
    respond_ephemeral,
    respond_error,
)

log = logging.getLogger("SafetyOtter")
PROJECT_ROOT = Path(__file__).resolve().parents[1]


async def is_nummer(interaction: discord.Interaction) -> bool:
    return has_nummer_role(interaction.user)


class EmbedBuilder(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.template_store = TemplateStore(
            PROJECT_ROOT / "data" / "embed_templates.json"
        )

    async def cog_load(self) -> None:
        if hasattr(self.bot, "cogsReady"):
            self.bot.cogsReady[Path(__file__).stem] = True
        log.info(LOG_COG_READY.format("Embed builder"))

    async def _load_source(
        self,
        interaction: discord.Interaction,
        message_link: str,
    ) -> tuple[EmbedDraft, SourceMessage]:
        if interaction.guild is None:
            raise DraftValidationError(
                "The embed builder can only be used in a server."
            )

        guild_id, channel_id, message_id = parse_message_link(message_link)
        if guild_id != interaction.guild.id:
            raise DraftValidationError(
                "The source message must be in the server where you ran `/embed`."
            )

        channel = interaction.guild.get_channel_or_thread(channel_id)
        if channel is None:
            try:
                channel = await interaction.guild.fetch_channel(channel_id)
            except discord.NotFound as exc:
                raise DraftValidationError(
                    "The source channel or thread no longer exists."
                ) from exc
            except discord.Forbidden as exc:
                raise DraftValidationError(
                    "I cannot access the source channel."
                ) from exc

        if not hasattr(channel, "fetch_message"):
            raise DraftValidationError(
                "The message link must point to a text channel or thread."
            )
        try:
            message = await channel.fetch_message(message_id)
        except discord.NotFound as exc:
            raise DraftValidationError("I could not find that source message.") from exc
        except discord.Forbidden as exc:
            raise DraftValidationError(
                "I need View Channel and Read Message History in the source channel."
            ) from exc

        if self.bot.user is None or message.author.id != self.bot.user.id:
            raise DraftValidationError(
                "For safety, only messages posted by Safety Otter can be loaded."
            )

        draft = EmbedDraft.from_message(message)
        source = SourceMessage(
            guild_id=message.guild.id,
            channel_id=message.channel.id,
            message_id=message.id,
            fingerprint=message_fingerprint(message),
            jump_url=message.jump_url,
        )
        return draft, source

    @app_commands.command(
        name="embed",
        description="Create, edit, duplicate, or move a custom embed.",
    )
    @app_commands.describe(
        message_link=("Optional Safety Otter message link to edit, duplicate, or move")
    )
    @app_commands.guilds(secret.GUILD_ID)
    @app_commands.guild_only()
    @app_commands.check(is_nummer)
    async def embed(
        self,
        interaction: discord.Interaction,
        message_link: str | None = None,
    ) -> None:
        if interaction.guild is None:
            await respond_error(
                interaction,
                "The embed builder can only be used in a server.",
            )
            return

        draft = EmbedDraft()
        source = None
        if message_link:
            try:
                draft, source = await self._load_source(interaction, message_link)
            except DraftValidationError as exc:
                await respond_error(interaction, exc)
                return
            except discord.HTTPException:
                log.exception("Could not load source message for embed builder")
                await respond_error(
                    interaction,
                    "Discord would not let me load that message. Check the bot logs.",
                )
                return

        view = EmbedBuilderView(
            bot=self.bot,
            owner_id=interaction.user.id,
            guild_id=interaction.guild.id,
            template_store=self.template_store,
            draft=draft,
            source=source,
        )
        await interaction.response.send_message(
            content=draft.preview_content(),
            embed=draft.preview_embed(),
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        view.message = await interaction.original_response()

    @embed.error
    async def embed_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, app_commands.CheckFailure):
            await respond_ephemeral(
                interaction,
                "You need the Nummer role to use the embed builder.",
            )
            return

        log.exception("Unhandled /embed command error", exc_info=error)
        await respond_error(
            interaction,
            "The embed builder hit an unexpected error. Check the bot logs.",
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(EmbedBuilder(bot))
