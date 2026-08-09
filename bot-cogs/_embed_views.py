from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import discord

from constants.constants import NUMMER

from ._embed_models import (
    MAX_FIELDS,
    MAX_LINK_BUTTONS,
    MENTION_MODE_LABELS,
    DraftValidationError,
    EmbedDraft,
    EmbedFieldDraft,
    LinkButtonDraft,
    SourceMessage,
    TemplateStore,
    TemplateStoreError,
    format_color,
    format_timestamp,
    message_fingerprint,
    optional_body,
    optional_text,
    parse_color,
    parse_inline,
    parse_mention_mode,
    parse_timestamp,
    truncate_component_label,
)

log = logging.getLogger("SafetyOtter")


class SourceChangedError(RuntimeError):
    """Raised when a source message changed after the editor loaded it."""


class MoveDeleteError(RuntimeError):
    def __init__(self, new_message: discord.Message) -> None:
        super().__init__(
            "The new copy was sent, but the original could not be deleted."
        )
        self.new_message = new_message


def has_nummer_role(user: discord.abc.User) -> bool:
    return isinstance(user, discord.Member) and any(
        role.id == NUMMER for role in user.roles
    )


async def respond_ephemeral(
    interaction: discord.Interaction,
    content: str,
    *,
    view: discord.ui.View | None = None,
) -> discord.WebhookMessage | None:
    if interaction.response.is_done():
        return await interaction.followup.send(
            content,
            ephemeral=True,
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
            wait=True,
        )

    await interaction.response.send_message(
        content,
        ephemeral=True,
        view=view,
        allowed_mentions=discord.AllowedMentions.none(),
    )
    try:
        return await interaction.original_response()
    except discord.HTTPException:
        return None


async def respond_error(
    interaction: discord.Interaction,
    error: Exception | str,
) -> None:
    message = str(error)
    await respond_ephemeral(interaction, f"⚠️ {message}")


class RestrictedView(discord.ui.View):
    def __init__(self, owner_id: int, *, timeout: float = 900) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await respond_ephemeral(
                interaction,
                "This editor belongs to someone else. Run `/embed` to open your own.",
            )
            return False
        if not has_nummer_role(interaction.user):
            await respond_ephemeral(
                interaction,
                "You need the Nummer role to use the embed builder.",
            )
            return False
        return True

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[Any],
    ) -> None:
        log.exception(
            "Embed builder view error on %s",
            getattr(item, "custom_id", type(item).__name__),
            exc_info=error,
        )
        try:
            await respond_error(
                interaction,
                "The embed builder hit an unexpected error. Check the bot logs.",
            )
        except discord.HTTPException:
            pass


class DraftModal(discord.ui.Modal):
    def __init__(self, editor: EmbedBuilderView, *, title: str) -> None:
        super().__init__(title=title, timeout=600)
        self.editor = editor

    async def commit(
        self,
        interaction: discord.Interaction,
        mutate: Callable[[EmbedDraft], None],
        *extra_views: DraftManagerView,
    ) -> None:
        try:
            await self.editor.apply_mutation(mutate)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return

        await interaction.response.defer()
        await self.editor.refresh_preview()
        for view in extra_views:
            await view.refresh()

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
    ) -> None:
        log.exception("Embed builder modal error", exc_info=error)
        try:
            await respond_error(
                interaction,
                "The embed builder hit an unexpected error. Check the bot logs.",
            )
        except discord.HTTPException:
            pass


class MainModal(DraftModal, title="Main Embed Content"):
    def __init__(self, editor: EmbedBuilderView) -> None:
        super().__init__(editor, title="Main Embed Content")
        self.embed_title = discord.ui.TextInput(
            label="Title",
            default=editor.draft.title,
            required=False,
            max_length=256,
        )
        self.description = discord.ui.TextInput(
            label="Description",
            default=editor.draft.description[:4000],
            required=False,
            max_length=4000,
            style=discord.TextStyle.paragraph,
        )
        self.description_ending = discord.ui.TextInput(
            label="Description ending",
            placeholder="Optional final 96 characters",
            default=editor.draft.description[4000:],
            required=False,
            max_length=96,
            style=discord.TextStyle.paragraph,
        )
        self.title_url = discord.ui.TextInput(
            label="Title URL",
            placeholder="https://example.com (optional)",
            default=editor.draft.title_url,
            required=False,
            max_length=2048,
        )
        self.add_item(self.embed_title)
        self.add_item(self.description)
        self.add_item(self.description_ending)
        self.add_item(self.title_url)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        def mutate(draft: EmbedDraft) -> None:
            draft.title = optional_text(self.embed_title.value)
            draft.description = optional_body(
                self.description.value + self.description_ending.value
            )
            draft.title_url = optional_text(self.title_url.value)

        await self.commit(interaction, mutate)


class AppearanceModal(DraftModal, title="Embed Appearance"):
    def __init__(self, editor: EmbedBuilderView) -> None:
        super().__init__(editor, title="Embed Appearance")
        self.color = discord.ui.TextInput(
            label="Color",
            placeholder="#5865F2, blurple, red, or blank",
            default=format_color(editor.draft.color),
            required=False,
            max_length=32,
        )
        self.timestamp = discord.ui.TextInput(
            label="Timestamp",
            placeholder="now, ISO timestamp, or blank",
            default=format_timestamp(editor.draft.timestamp),
            required=False,
            max_length=64,
        )
        self.add_item(self.color)
        self.add_item(self.timestamp)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            color = parse_color(self.color.value)
            timestamp = parse_timestamp(self.timestamp.value)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return

        def mutate(draft: EmbedDraft) -> None:
            draft.color = color
            draft.timestamp = timestamp

        await self.commit(interaction, mutate)


class AuthorModal(DraftModal, title="Embed Author"):
    def __init__(self, editor: EmbedBuilderView) -> None:
        super().__init__(editor, title="Embed Author")
        self.author_name = discord.ui.TextInput(
            label="Author name",
            default=editor.draft.author_name,
            required=False,
            max_length=256,
        )
        self.author_url = discord.ui.TextInput(
            label="Author URL",
            placeholder="https://example.com (optional)",
            default=editor.draft.author_url,
            required=False,
            max_length=2048,
        )
        self.author_icon_url = discord.ui.TextInput(
            label="Author icon URL",
            placeholder="https://example.com/icon.png (optional)",
            default=editor.draft.author_icon_url,
            required=False,
            max_length=2048,
        )
        self.add_item(self.author_name)
        self.add_item(self.author_url)
        self.add_item(self.author_icon_url)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        def mutate(draft: EmbedDraft) -> None:
            draft.author_name = optional_text(self.author_name.value)
            draft.author_url = optional_text(self.author_url.value)
            draft.author_icon_url = optional_text(self.author_icon_url.value)

        await self.commit(interaction, mutate)


class MediaModal(DraftModal, title="Embed Images"):
    def __init__(self, editor: EmbedBuilderView) -> None:
        super().__init__(editor, title="Embed Images")
        self.thumbnail_url = discord.ui.TextInput(
            label="Thumbnail URL",
            placeholder="Small image in the upper-right",
            default=editor.draft.thumbnail_url,
            required=False,
            max_length=2048,
        )
        self.image_url = discord.ui.TextInput(
            label="Large image URL",
            placeholder="Large image below the embed",
            default=editor.draft.image_url,
            required=False,
            max_length=2048,
        )
        self.add_item(self.thumbnail_url)
        self.add_item(self.image_url)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        def mutate(draft: EmbedDraft) -> None:
            draft.thumbnail_url = optional_text(self.thumbnail_url.value)
            draft.image_url = optional_text(self.image_url.value)

        await self.commit(interaction, mutate)


class FooterModal(DraftModal, title="Embed Footer"):
    def __init__(self, editor: EmbedBuilderView) -> None:
        super().__init__(editor, title="Embed Footer")
        self.footer_text = discord.ui.TextInput(
            label="Footer text",
            default=editor.draft.footer_text,
            required=False,
            max_length=2048,
            style=discord.TextStyle.paragraph,
        )
        self.footer_icon_url = discord.ui.TextInput(
            label="Footer icon URL",
            placeholder="https://example.com/icon.png (optional)",
            default=editor.draft.footer_icon_url,
            required=False,
            max_length=2048,
        )
        self.add_item(self.footer_text)
        self.add_item(self.footer_icon_url)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        def mutate(draft: EmbedDraft) -> None:
            draft.footer_text = optional_body(self.footer_text.value)
            draft.footer_icon_url = optional_text(self.footer_icon_url.value)

        await self.commit(interaction, mutate)


class MessageModal(DraftModal, title="Message Content and Mentions"):
    def __init__(self, editor: EmbedBuilderView) -> None:
        super().__init__(editor, title="Message Content and Mentions")
        self.content = discord.ui.TextInput(
            label="Text above the embed",
            default=editor.draft.content,
            required=False,
            max_length=2000,
            style=discord.TextStyle.paragraph,
        )
        self.mentions = discord.ui.TextInput(
            label="Allowed mentions",
            placeholder="none, users, users + roles, or all",
            default=MENTION_MODE_LABELS[editor.draft.mention_mode],
            required=True,
            max_length=20,
        )
        self.add_item(self.content)
        self.add_item(self.mentions)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            mention_mode = parse_mention_mode(self.mentions.value)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return

        def mutate(draft: EmbedDraft) -> None:
            draft.content = optional_body(self.content.value)
            draft.mention_mode = mention_mode

        await self.commit(interaction, mutate)


class DraftManagerView(RestrictedView):
    def __init__(
        self,
        editor: EmbedBuilderView,
        *,
        timeout: float = 600,
    ) -> None:
        super().__init__(editor.owner_id, timeout=timeout)
        self.editor = editor

    async def refresh(self) -> None:
        if self.message is None:
            return
        self.sync_controls()
        try:
            await self.message.edit(
                content=self.render_content(),
                view=self,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.NotFound, discord.HTTPException):
            pass

    def sync_controls(self) -> None:
        pass

    def render_content(self) -> str:
        return "Embed builder tools"


class FieldSelect(discord.ui.Select["FieldManagerView"]):
    def __init__(self, manager: FieldManagerView) -> None:
        self.manager = manager
        options = [
            discord.SelectOption(
                label=truncate_component_label(
                    f"{index + 1}. {item.name}",
                    100,
                ),
                description="Inline" if item.inline else "Full width",
                value=str(index),
                default=index == manager.selected_index,
            )
            for index, item in enumerate(manager.editor.draft.fields)
        ]
        super().__init__(
            placeholder="Select a field",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.manager.selected_index = int(self.values[0])
        await interaction.response.defer()
        await self.manager.refresh()


class FieldModal(DraftModal, title="Embed Field"):
    def __init__(
        self,
        manager: FieldManagerView,
        index: int | None,
    ) -> None:
        super().__init__(
            manager.editor,
            title="Add Embed Field" if index is None else "Edit Embed Field",
        )
        self.manager = manager
        self.index = index
        existing = (
            manager.editor.draft.fields[index]
            if index is not None
            else EmbedFieldDraft("", "", False)
        )
        self.field_name = discord.ui.TextInput(
            label="Field name",
            default=existing.name,
            required=True,
            max_length=256,
        )
        self.field_value = discord.ui.TextInput(
            label="Field value",
            default=existing.value,
            required=True,
            max_length=1024,
            style=discord.TextStyle.paragraph,
        )
        self.inline = discord.ui.TextInput(
            label="Inline?",
            placeholder="yes or no",
            default="yes" if existing.inline else "no",
            required=True,
            max_length=5,
        )
        self.add_item(self.field_name)
        self.add_item(self.field_value)
        self.add_item(self.inline)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            inline = parse_inline(self.inline.value)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return

        item = EmbedFieldDraft(
            name=optional_text(self.field_name.value),
            value=optional_body(self.field_value.value),
            inline=inline,
        )

        def mutate(draft: EmbedDraft) -> None:
            if self.index is None:
                if len(draft.fields) >= MAX_FIELDS:
                    raise DraftValidationError(
                        f"An embed can contain at most {MAX_FIELDS} fields."
                    )
                draft.fields.append(item)
                self.manager.selected_index = len(draft.fields) - 1
            else:
                if self.index >= len(draft.fields):
                    raise DraftValidationError("That field no longer exists.")
                draft.fields[self.index] = item
                self.manager.selected_index = self.index

        await self.commit(interaction, mutate, self.manager)


class FieldManagerView(DraftManagerView):
    def __init__(self, editor: EmbedBuilderView) -> None:
        self.selected_index: int | None = 0 if editor.draft.fields else None
        super().__init__(editor)
        self.sync_controls()

    def sync_controls(self) -> None:
        for child in list(self.children):
            if isinstance(child, FieldSelect):
                self.remove_item(child)
        if self.editor.draft.fields:
            if self.selected_index is None:
                self.selected_index = 0
            self.selected_index = min(
                self.selected_index,
                len(self.editor.draft.fields) - 1,
            )
            self.add_item(FieldSelect(self))
        else:
            self.selected_index = None

        selected = self.selected_index is not None
        self.add_field.disabled = len(self.editor.draft.fields) >= MAX_FIELDS
        self.edit_field.disabled = not selected
        self.delete_field.disabled = not selected
        self.move_up.disabled = not selected or self.selected_index == 0
        self.move_down.disabled = (
            not selected or self.selected_index == len(self.editor.draft.fields) - 1
        )
        self.move_to_top.disabled = not selected or self.selected_index == 0
        self.move_to_bottom.disabled = (
            not selected or self.selected_index == len(self.editor.draft.fields) - 1
        )

    def render_content(self) -> str:
        if self.selected_index is None:
            return f"### Embed Fields\nNo fields yet. Add up to {MAX_FIELDS} fields."
        item = self.editor.draft.fields[self.selected_index]
        value = item.value
        if len(value) > 1000:
            value = f"{value[:999]}…"
        return (
            f"### Embed Fields ({len(self.editor.draft.fields)}/{MAX_FIELDS})\n"
            f"**Selected:** {self.selected_index + 1}. {item.name}\n"
            f"{value}\n"
            f"-# {'Inline' if item.inline else 'Full width'}"
        )

    @discord.ui.button(label="Add", style=discord.ButtonStyle.success, row=1)
    async def add_field(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(FieldModal(self, None))

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.primary, row=1)
    async def edit_field(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(FieldModal(self, self.selected_index))

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger, row=1)
    async def delete_field(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        index = self.selected_index
        if index is None:
            await respond_error(interaction, "Select a field first.")
            return

        def mutate(draft: EmbedDraft) -> None:
            if index >= len(draft.fields):
                raise DraftValidationError("That field no longer exists.")
            del draft.fields[index]

        try:
            await self.editor.apply_mutation(mutate)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return
        self.selected_index = (
            min(index, len(self.editor.draft.fields) - 1)
            if self.editor.draft.fields
            else None
        )
        await interaction.response.defer()
        await self.editor.refresh_preview()
        await self.refresh()

    async def _move_to(
        self,
        interaction: discord.Interaction,
        new_index: int,
    ) -> None:
        index = self.selected_index
        if index is None:
            await respond_error(interaction, "Select a field first.")
            return

        def mutate(draft: EmbedDraft) -> None:
            if not 0 <= new_index < len(draft.fields):
                raise DraftValidationError("That field cannot move any farther.")
            if index == new_index:
                raise DraftValidationError("That field is already in that position.")
            field = draft.fields.pop(index)
            draft.fields.insert(new_index, field)

        try:
            await self.editor.apply_mutation(mutate)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return
        self.selected_index = new_index
        await interaction.response.defer()
        await self.editor.refresh_preview()
        await self.refresh()

    @discord.ui.button(label="Move Up", style=discord.ButtonStyle.secondary, row=1)
    async def move_up(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.selected_index is None:
            await respond_error(interaction, "Select a field first.")
            return
        await self._move_to(interaction, self.selected_index - 1)

    @discord.ui.button(label="Move Down", style=discord.ButtonStyle.secondary, row=1)
    async def move_down(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.selected_index is None:
            await respond_error(interaction, "Select a field first.")
            return
        await self._move_to(interaction, self.selected_index + 1)

    @discord.ui.button(
        label="Move to Top",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def move_to_top(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._move_to(interaction, 0)

    @discord.ui.button(
        label="Move to Bottom",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def move_to_bottom(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._move_to(interaction, len(self.editor.draft.fields) - 1)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary, row=2)
    async def close(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Field manager closed.",
            view=None,
        )


class LinkSelect(discord.ui.Select["LinkManagerView"]):
    def __init__(self, manager: LinkManagerView) -> None:
        self.manager = manager
        options = [
            discord.SelectOption(
                label=truncate_component_label(
                    f"{index + 1}. {item.label or item.emoji or 'Link button'}",
                    100,
                ),
                description=truncate_component_label(item.url, 100),
                value=str(index),
                default=index == manager.selected_index,
            )
            for index, item in enumerate(manager.editor.draft.link_buttons)
        ]
        super().__init__(
            placeholder="Select a link button",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.manager.selected_index = int(self.values[0])
        await interaction.response.defer()
        await self.manager.refresh()


class LinkModal(DraftModal, title="Link Button"):
    def __init__(
        self,
        manager: LinkManagerView,
        index: int | None,
    ) -> None:
        super().__init__(
            manager.editor,
            title="Add Link Button" if index is None else "Edit Link Button",
        )
        self.manager = manager
        self.index = index
        existing = (
            manager.editor.draft.link_buttons[index]
            if index is not None
            else LinkButtonDraft("", "", "")
        )
        self.label_input = discord.ui.TextInput(
            label="Button label",
            default=existing.label,
            required=False,
            max_length=80,
        )
        self.url_input = discord.ui.TextInput(
            label="Button URL",
            placeholder="https://example.com",
            default=existing.url,
            required=True,
            max_length=2048,
        )
        self.emoji_input = discord.ui.TextInput(
            label="Emoji",
            placeholder="Optional Unicode or custom Discord emoji",
            default=existing.emoji,
            required=False,
            max_length=100,
        )
        self.add_item(self.label_input)
        self.add_item(self.url_input)
        self.add_item(self.emoji_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        item = LinkButtonDraft(
            label=optional_text(self.label_input.value),
            url=optional_text(self.url_input.value),
            emoji=optional_text(self.emoji_input.value),
        )

        def mutate(draft: EmbedDraft) -> None:
            if self.index is None:
                if len(draft.link_buttons) >= MAX_LINK_BUTTONS:
                    raise DraftValidationError(
                        f"A message can contain at most {MAX_LINK_BUTTONS} link buttons."
                    )
                draft.link_buttons.append(item)
                self.manager.selected_index = len(draft.link_buttons) - 1
            else:
                if self.index >= len(draft.link_buttons):
                    raise DraftValidationError("That link button no longer exists.")
                draft.link_buttons[self.index] = item
                self.manager.selected_index = self.index

        await self.commit(interaction, mutate, self.manager)


class LinkManagerView(DraftManagerView):
    def __init__(self, editor: EmbedBuilderView) -> None:
        self.selected_index: int | None = 0 if editor.draft.link_buttons else None
        super().__init__(editor)
        self.sync_controls()

    def sync_controls(self) -> None:
        for child in list(self.children):
            if isinstance(child, LinkSelect):
                self.remove_item(child)
        if self.editor.draft.link_buttons:
            if self.selected_index is None:
                self.selected_index = 0
            self.selected_index = min(
                self.selected_index,
                len(self.editor.draft.link_buttons) - 1,
            )
            self.add_item(LinkSelect(self))
        else:
            self.selected_index = None

        selected = self.selected_index is not None
        self.add_link.disabled = len(self.editor.draft.link_buttons) >= MAX_LINK_BUTTONS
        self.edit_link.disabled = not selected
        self.delete_link.disabled = not selected
        self.move_up.disabled = not selected or self.selected_index == 0
        self.move_down.disabled = (
            not selected
            or self.selected_index == len(self.editor.draft.link_buttons) - 1
        )

    def render_content(self) -> str:
        if self.selected_index is None:
            return (
                f"### Link Buttons\nNo link buttons yet. Add up to {MAX_LINK_BUTTONS}."
            )
        item = self.editor.draft.link_buttons[self.selected_index]
        return (
            f"### Link Buttons "
            f"({len(self.editor.draft.link_buttons)}/{MAX_LINK_BUTTONS})\n"
            f"**Selected:** {item.emoji} {item.label or 'Emoji-only button'}\n"
            f"<{item.url}>"
        )

    @discord.ui.button(label="Add", style=discord.ButtonStyle.success, row=1)
    async def add_link(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(LinkModal(self, None))

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.primary, row=1)
    async def edit_link(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(LinkModal(self, self.selected_index))

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger, row=1)
    async def delete_link(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        index = self.selected_index
        if index is None:
            await respond_error(interaction, "Select a link button first.")
            return

        def mutate(draft: EmbedDraft) -> None:
            if index >= len(draft.link_buttons):
                raise DraftValidationError("That link button no longer exists.")
            del draft.link_buttons[index]

        try:
            await self.editor.apply_mutation(mutate)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return
        self.selected_index = (
            min(index, len(self.editor.draft.link_buttons) - 1)
            if self.editor.draft.link_buttons
            else None
        )
        await interaction.response.defer()
        await self.editor.refresh_preview()
        await self.refresh()

    async def _move(self, interaction: discord.Interaction, offset: int) -> None:
        index = self.selected_index
        if index is None:
            await respond_error(interaction, "Select a link button first.")
            return
        new_index = index + offset

        def mutate(draft: EmbedDraft) -> None:
            if not 0 <= new_index < len(draft.link_buttons):
                raise DraftValidationError("That link button cannot move any farther.")
            draft.link_buttons[index], draft.link_buttons[new_index] = (
                draft.link_buttons[new_index],
                draft.link_buttons[index],
            )

        try:
            await self.editor.apply_mutation(mutate)
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return
        self.selected_index = new_index
        await interaction.response.defer()
        await self.editor.refresh_preview()
        await self.refresh()

    @discord.ui.button(label="Move Up", style=discord.ButtonStyle.secondary, row=1)
    async def move_up(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._move(interaction, -1)

    @discord.ui.button(label="Move Down", style=discord.ButtonStyle.secondary, row=1)
    async def move_down(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._move(interaction, 1)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary, row=2)
    async def close(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Link-button manager closed.",
            view=None,
        )


class TemplateSelect(discord.ui.Select["TemplateManagerView"]):
    def __init__(self, manager: TemplateManagerView) -> None:
        self.manager = manager
        options = [
            discord.SelectOption(
                label=truncate_component_label(name, 100),
                value=name,
                default=name == manager.selected_name,
            )
            for name in manager.templates
        ]
        super().__init__(
            placeholder="Select a saved template",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.manager.selected_name = self.values[0]
        self.manager.confirming_delete = False
        await interaction.response.defer()
        await self.manager.refresh()


class SaveTemplateModal(DraftModal, title="Save Embed Template"):
    def __init__(self, manager: TemplateManagerView) -> None:
        super().__init__(manager.editor, title="Save Embed Template")
        self.manager = manager
        self.template_name = discord.ui.TextInput(
            label="Template name",
            placeholder="Example: Recruitment Announcement",
            required=True,
            max_length=50,
        )
        self.add_item(self.template_name)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            name = await self.manager.store.save(
                self.editor.guild_id,
                self.template_name.value,
                self.editor.draft,
                overwrite=False,
            )
        except (TemplateStoreError, DraftValidationError) as exc:
            await respond_error(interaction, exc)
            return

        self.manager.selected_name = name
        await interaction.response.defer()
        await self.manager.reload_templates()
        await self.manager.refresh()


class TemplateManagerView(DraftManagerView):
    def __init__(
        self,
        editor: EmbedBuilderView,
        store: TemplateStore,
        templates: dict[str, dict[str, Any]],
    ) -> None:
        self.store = store
        self.templates = templates
        self.selected_name: str | None = next(iter(templates), None)
        self.confirming_delete = False
        super().__init__(editor)
        self.sync_controls()

    async def reload_templates(self) -> None:
        self.templates = await self.store.list(self.editor.guild_id)
        if self.selected_name not in self.templates:
            self.selected_name = next(iter(self.templates), None)
        self.confirming_delete = False

    def sync_controls(self) -> None:
        for child in list(self.children):
            if isinstance(child, TemplateSelect):
                self.remove_item(child)
        if self.templates:
            if self.selected_name not in self.templates:
                self.selected_name = next(iter(self.templates))
            self.add_item(TemplateSelect(self))
        else:
            self.selected_name = None

        selected = self.selected_name is not None
        self.load_template.disabled = not selected
        self.overwrite_template.disabled = not selected
        self.delete_template.disabled = not selected
        self.delete_template.label = (
            "Confirm Delete" if self.confirming_delete else "Delete"
        )

    def render_content(self) -> str:
        if not self.templates:
            return "### Embed Templates\nNo saved templates yet."
        return (
            f"### Embed Templates ({len(self.templates)})\n"
            f"**Selected:** {self.selected_name}\n"
            "-# Templates include the embed, message text, mention setting, and link buttons."
        )

    @discord.ui.button(label="Save New", style=discord.ButtonStyle.success, row=1)
    async def save_new(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(SaveTemplateModal(self))

    @discord.ui.button(label="Load", style=discord.ButtonStyle.primary, row=1)
    async def load_template(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        name = self.selected_name
        if not name:
            await respond_error(interaction, "Select a template first.")
            return
        try:
            draft = EmbedDraft.from_dict(self.templates[name])
            await self.editor.replace_draft(draft)
        except (DraftValidationError, KeyError) as exc:
            await respond_error(
                interaction,
                f"That template could not be loaded: {exc}",
            )
            return

        await interaction.response.defer()
        await self.editor.refresh_preview()
        await self.refresh()

    @discord.ui.button(label="Overwrite", style=discord.ButtonStyle.secondary, row=1)
    async def overwrite_template(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        name = self.selected_name
        if not name:
            await respond_error(interaction, "Select a template first.")
            return
        try:
            await self.store.save(
                self.editor.guild_id,
                name,
                self.editor.draft,
                overwrite=True,
            )
        except (TemplateStoreError, DraftValidationError) as exc:
            await respond_error(interaction, exc)
            return

        await interaction.response.defer()
        await self.reload_templates()
        await self.refresh()

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger, row=1)
    async def delete_template(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        name = self.selected_name
        if not name:
            await respond_error(interaction, "Select a template first.")
            return

        if not self.confirming_delete:
            self.confirming_delete = True
            await interaction.response.defer()
            await self.refresh()
            return

        try:
            await self.store.delete(self.editor.guild_id, name)
        except TemplateStoreError as exc:
            await respond_error(interaction, exc)
            return
        await interaction.response.defer()
        await self.reload_templates()
        await self.refresh()

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary, row=1)
    async def close(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Template manager closed.",
            view=None,
        )


class DestinationChannelSelect(discord.ui.ChannelSelect["DestinationView"]):
    def __init__(self, manager: DestinationView) -> None:
        self.manager = manager
        super().__init__(
            placeholder="Choose a destination channel",
            min_values=1,
            max_values=1,
            channel_types=[
                discord.ChannelType.text,
                discord.ChannelType.news,
                discord.ChannelType.public_thread,
                discord.ChannelType.private_thread,
                discord.ChannelType.news_thread,
            ],
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.manager.channel_id = self.values[0].id
        self.manager.confirm.disabled = False
        await interaction.response.edit_message(
            content=self.manager.render_content(),
            view=self.manager,
        )


class DestinationView(DraftManagerView):
    def __init__(
        self,
        editor: EmbedBuilderView,
        *,
        mode: str,
    ) -> None:
        self.mode = mode
        self.channel_id: int | None = None
        super().__init__(editor)
        self.add_item(DestinationChannelSelect(self))
        self.confirm.label = (
            "Move Message"
            if mode == "move"
            else ("Duplicate" if editor.source else "Publish")
        )
        self.confirm.style = (
            discord.ButtonStyle.danger
            if mode == "move"
            else discord.ButtonStyle.success
        )
        self.confirm.disabled = True

    def render_content(self) -> str:
        action = (
            "move the source message"
            if self.mode == "move"
            else ("send a duplicate" if self.editor.source else "publish this message")
        )
        if self.channel_id is None:
            return f"Choose where to {action}."
        return f"Ready to {action} in <#{self.channel_id}>."

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success, row=1)
    async def confirm(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.channel_id is None or interaction.guild is None:
            await respond_error(interaction, "Choose a destination channel first.")
            return

        channel = interaction.guild.get_channel_or_thread(self.channel_id)
        if channel is None:
            try:
                fetched = await interaction.guild.fetch_channel(self.channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await respond_error(interaction, "That channel is no longer available.")
                return
            channel = fetched

        try:
            self.editor.check_destination(channel)
            await interaction.response.defer(ephemeral=True, thinking=True)
            if self.mode == "move":
                result = await self.editor.move_source(channel)
                outcome = f"Moved the embed to [this message]({result.jump_url})."
            else:
                result = await self.editor.publish_copy(channel)
                verb = "Duplicated" if self.editor.source else "Published"
                outcome = f"{verb} the embed in [this message]({result.jump_url})."
        except MoveDeleteError as exc:
            outcome = (
                "The new copy was sent, but I could not delete the original. "
                f"[Open the new copy]({exc.new_message.jump_url})."
            )
        except (DraftValidationError, SourceChangedError) as exc:
            await interaction.edit_original_response(
                content=f"⚠️ {exc}",
                view=None,
            )
            self.stop()
            return
        except discord.Forbidden:
            await interaction.edit_original_response(
                content=(
                    "⚠️ I do not have permission to complete that action in "
                    "the selected channel."
                ),
                view=None,
            )
            self.stop()
            return
        except discord.HTTPException:
            log.exception("Discord rejected an embed publish/move action")
            await interaction.edit_original_response(
                content="⚠️ Discord rejected that action. Check the bot logs.",
                view=None,
            )
            self.stop()
            return

        self.stop()
        await interaction.edit_original_response(content=outcome, view=None)
        await self.editor.refresh_preview()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(content="Action cancelled.", view=None)


class ConfirmUpdateView(DraftManagerView):
    def render_content(self) -> str:
        return "Update the original message with the current draft?"

    @discord.ui.button(
        label="Update Message",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def confirm(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            message = await self.editor.update_source()
        except (DraftValidationError, SourceChangedError) as exc:
            await interaction.edit_original_response(
                content=f"⚠️ {exc}",
                view=None,
            )
            self.stop()
            return
        except discord.Forbidden:
            await interaction.edit_original_response(
                content="⚠️ I no longer have permission to edit that message.",
                view=None,
            )
            self.stop()
            return
        except discord.HTTPException:
            log.exception("Discord rejected an embed update")
            await interaction.edit_original_response(
                content="⚠️ Discord rejected that update. Check the bot logs.",
                view=None,
            )
            self.stop()
            return

        self.stop()
        await interaction.edit_original_response(
            content=f"Updated [the original message]({message.jump_url}).",
            view=None,
        )
        await self.editor.refresh_preview()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=0)
    async def cancel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(content="Update cancelled.", view=None)


class ConfirmResetView(DraftManagerView):
    def render_content(self) -> str:
        return "Clear the current draft? This does not change a posted message."

    @discord.ui.button(
        label="Clear Draft",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def confirm(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self.editor.replace_draft(EmbedDraft())
        await interaction.response.edit_message(content="Draft cleared.", view=None)
        self.stop()
        await self.editor.refresh_preview()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=0)
    async def cancel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(content="Reset cancelled.", view=None)


class EmbedBuilderView(RestrictedView):
    def __init__(
        self,
        *,
        bot: discord.Client,
        owner_id: int,
        guild_id: int,
        template_store: TemplateStore,
        draft: EmbedDraft | None = None,
        source: SourceMessage | None = None,
    ) -> None:
        super().__init__(owner_id, timeout=900)
        self.bot = bot
        self.guild_id = guild_id
        self.template_store = template_store
        self.draft = draft or EmbedDraft()
        self.source = source
        self._state_lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._action_lock = asyncio.Lock()
        self.sync_controls()

    def sync_controls(self) -> None:
        self.fields.label = f"Fields ({len(self.draft.fields)})"
        self.links.label = f"Links ({len(self.draft.link_buttons)})"
        self.publish.label = "Duplicate" if self.source else "Publish"
        self.update_original.disabled = self.source is None
        self.move_original.disabled = self.source is None

    async def apply_mutation(
        self,
        mutate: Callable[[EmbedDraft], None],
    ) -> None:
        async with self._state_lock:
            candidate = self.draft.clone()
            mutate(candidate)
            candidate.validate()
            self.draft = candidate

    async def replace_draft(self, draft: EmbedDraft) -> None:
        draft.validate()
        async with self._state_lock:
            self.draft = draft.clone()

    async def refresh_preview(self) -> None:
        if self.message is None:
            return
        async with self._refresh_lock:
            self.sync_controls()
            try:
                await self.message.edit(
                    content=self.draft.preview_content(),
                    embed=self.draft.preview_embed(),
                    view=self,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.NotFound, discord.HTTPException):
                pass

    async def _open_manager(
        self,
        interaction: discord.Interaction,
        manager: DraftManagerView,
    ) -> None:
        manager.sync_controls()
        manager.message = await respond_ephemeral(
            interaction,
            manager.render_content(),
            view=manager,
        )

    async def _get_source_message(self, *, require_unchanged: bool) -> discord.Message:
        if self.source is None:
            raise DraftValidationError(
                "This editor was not opened from an existing message."
            )
        guild = self.bot.get_guild(self.source.guild_id)
        if guild is None:
            raise DraftValidationError("The source server is no longer available.")

        channel = guild.get_channel_or_thread(self.source.channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(self.source.channel_id)
            except (discord.NotFound, discord.Forbidden) as exc:
                raise DraftValidationError(
                    "The source channel is no longer available."
                ) from exc
        if not hasattr(channel, "fetch_message"):
            raise DraftValidationError("The source is not in a message channel.")

        try:
            message = await channel.fetch_message(self.source.message_id)
        except discord.NotFound as exc:
            raise DraftValidationError("The source message no longer exists.") from exc

        if self.bot.user is None or message.author.id != self.bot.user.id:
            raise DraftValidationError(
                "For safety, only messages posted by Safety Otter can be changed."
            )
        if (
            require_unchanged
            and message_fingerprint(message) != self.source.fingerprint
        ):
            raise SourceChangedError(
                "The source message changed after this editor opened. "
                "Close it and run `/embed` again with the message link."
            )
        return message

    def check_destination(self, channel: Any) -> None:
        guild = getattr(channel, "guild", None)
        if (
            guild is None
            or guild.id != self.guild_id
            or guild.me is None
            or not isinstance(channel, (discord.TextChannel, discord.Thread))
        ):
            raise DraftValidationError("Choose a channel in this server.")

        permissions = channel.permissions_for(guild.me)
        if not permissions.view_channel:
            raise DraftValidationError("I cannot view the selected channel.")
        if isinstance(channel, discord.Thread):
            if not permissions.send_messages_in_threads:
                raise DraftValidationError(
                    "I cannot send messages in the selected thread."
                )
        elif not permissions.send_messages:
            raise DraftValidationError(
                "I cannot send messages in the selected channel."
            )

    async def publish_copy(self, channel: Any) -> discord.Message:
        self.check_destination(channel)
        kwargs = self.draft.send_kwargs()
        if self.draft.has_embed:
            permissions = channel.permissions_for(channel.guild.me)
            if not permissions.embed_links:
                raise DraftValidationError(
                    "I need the Embed Links permission in that channel."
                )
        async with self._action_lock:
            return await channel.send(**kwargs)

    async def update_source(self) -> discord.Message:
        kwargs = self.draft.send_kwargs()
        async with self._action_lock:
            message = await self._get_source_message(require_unchanged=True)
            permissions = message.channel.permissions_for(message.guild.me)
            if self.draft.has_embed and not permissions.embed_links:
                raise DraftValidationError(
                    "I need the Embed Links permission in the source channel."
                )
            updated = await message.edit(**kwargs)
            self.source = SourceMessage(
                guild_id=updated.guild.id,
                channel_id=updated.channel.id,
                message_id=updated.id,
                fingerprint=message_fingerprint(updated),
                jump_url=updated.jump_url,
            )
            return updated

    async def move_source(self, channel: Any) -> discord.Message:
        self.check_destination(channel)
        kwargs = self.draft.send_kwargs()
        if self.draft.has_embed:
            permissions = channel.permissions_for(channel.guild.me)
            if not permissions.embed_links:
                raise DraftValidationError(
                    "I need the Embed Links permission in that channel."
                )

        async with self._action_lock:
            source = await self._get_source_message(require_unchanged=True)
            if source.channel.id == channel.id:
                raise DraftValidationError(
                    "Choose a different channel when moving a message."
                )
            new_message = await channel.send(**kwargs)
            try:
                await source.delete()
            except (discord.Forbidden, discord.HTTPException) as exc:
                raise MoveDeleteError(new_message) from exc

            self.source = SourceMessage(
                guild_id=new_message.guild.id,
                channel_id=new_message.channel.id,
                message_id=new_message.id,
                fingerprint=message_fingerprint(new_message),
                jump_url=new_message.jump_url,
            )
            return new_message

    @discord.ui.button(label="Main", style=discord.ButtonStyle.primary, row=0)
    async def main(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(MainModal(self))

    @discord.ui.button(label="Appearance", style=discord.ButtonStyle.primary, row=0)
    async def appearance(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(AppearanceModal(self))

    @discord.ui.button(label="Author", style=discord.ButtonStyle.primary, row=0)
    async def author(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(AuthorModal(self))

    @discord.ui.button(label="Images", style=discord.ButtonStyle.primary, row=0)
    async def images(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(MediaModal(self))

    @discord.ui.button(label="Footer", style=discord.ButtonStyle.primary, row=0)
    async def footer(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(FooterModal(self))

    @discord.ui.button(label="Message", style=discord.ButtonStyle.secondary, row=1)
    async def message_content(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_modal(MessageModal(self))

    @discord.ui.button(label="Fields", style=discord.ButtonStyle.secondary, row=1)
    async def fields(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._open_manager(interaction, FieldManagerView(self))

    @discord.ui.button(label="Links", style=discord.ButtonStyle.secondary, row=1)
    async def links(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._open_manager(interaction, LinkManagerView(self))

    @discord.ui.button(label="Templates", style=discord.ButtonStyle.secondary, row=1)
    async def templates(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        try:
            templates = await self.template_store.list(self.guild_id)
        except TemplateStoreError as exc:
            log.exception("Could not load embed templates")
            await respond_error(interaction, exc)
            return
        await self._open_manager(
            interaction,
            TemplateManagerView(self, self.template_store, templates),
        )

    @discord.ui.button(label="Clear", style=discord.ButtonStyle.secondary, row=1)
    async def clear(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self._open_manager(interaction, ConfirmResetView(self))

    @discord.ui.button(label="Publish", style=discord.ButtonStyle.success, row=2)
    async def publish(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        try:
            self.draft.send_kwargs()
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return
        await self._open_manager(
            interaction,
            DestinationView(self, mode="publish"),
        )

    @discord.ui.button(
        label="Update Original",
        style=discord.ButtonStyle.danger,
        row=2,
    )
    async def update_original(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        try:
            self.draft.send_kwargs()
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return
        await self._open_manager(interaction, ConfirmUpdateView(self))

    @discord.ui.button(
        label="Move Original",
        style=discord.ButtonStyle.danger,
        row=2,
    )
    async def move_original(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        try:
            self.draft.send_kwargs()
        except DraftValidationError as exc:
            await respond_error(interaction, exc)
            return
        await self._open_manager(
            interaction,
            DestinationView(self, mode="move"),
        )

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary, row=2)
    async def close(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Embed builder closed.",
            embeds=[],
            view=None,
        )

    async def on_timeout(self) -> None:
        for child in self.children:
            if hasattr(child, "disabled"):
                child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass
