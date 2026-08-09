from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import discord

MAX_EMBED_CHARACTERS = 6000
MAX_FIELDS = 25
MAX_LINK_BUTTONS = 25
MAX_TEMPLATES = 25
MAX_TEMPLATE_NAME = 50

MESSAGE_LINK_PATTERN = re.compile(
    r"^https?://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/"
    r"channels/(?P<guild>\d+)/(?P<channel>\d+)/(?P<message>\d+)/?$",
    re.IGNORECASE,
)

COLOR_NAMES = {
    "aqua": 0x1ABC9C,
    "black": 0x000000,
    "blue": 0x3498DB,
    "blurple": 0x5865F2,
    "dark blue": 0x206694,
    "dark green": 0x1F8B4C,
    "dark grey": 0x607D8B,
    "dark gray": 0x607D8B,
    "dark orange": 0xA84300,
    "dark purple": 0x71368A,
    "dark red": 0x992D22,
    "fuchsia": 0xEB459E,
    "gold": 0xF1C40F,
    "green": 0x2ECC71,
    "grey": 0x95A5A6,
    "gray": 0x95A5A6,
    "light grey": 0x979C9F,
    "light gray": 0x979C9F,
    "magenta": 0xE91E63,
    "orange": 0xE67E22,
    "purple": 0x9B59B6,
    "red": 0xE74C3C,
    "teal": 0x11806A,
    "white": 0xFFFFFF,
    "yellow": 0xFEE75C,
}

MENTION_MODE_LABELS = {
    "none": "None",
    "users": "Users only",
    "users_roles": "Users + roles",
    "all": "All mentions",
}


class DraftValidationError(ValueError):
    """Raised when a draft cannot be represented safely by Discord."""


class TemplateStoreError(RuntimeError):
    """Raised when template persistence fails."""


class TemplateExistsError(TemplateStoreError):
    """Raised when a template name is already in use."""


class TemplateLimitError(TemplateStoreError):
    """Raised when a guild has reached its template limit."""


def optional_text(value: str | None) -> str:
    return (value or "").strip()


def optional_body(value: str | None) -> str:
    text = value or ""
    return text if text.strip() else ""


def _require_length(value: str, limit: int, label: str) -> None:
    if len(value) > limit:
        raise DraftValidationError(f"{label} cannot exceed {limit:,} characters.")


def validate_http_url(value: str, label: str) -> None:
    if not value:
        return

    parsed = urlparse(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise DraftValidationError(
            f"{label} must be a complete http:// or https:// URL."
        )

    if len(value) > 2048:
        raise DraftValidationError(f"{label} cannot exceed 2,048 characters.")


def parse_color(value: str) -> int | None:
    cleaned = optional_text(value).lower()
    if not cleaned or cleaned in {"none", "default", "clear"}:
        return None

    if cleaned in COLOR_NAMES:
        return COLOR_NAMES[cleaned]

    cleaned = cleaned.removeprefix("#").removeprefix("0x")
    if not re.fullmatch(r"[0-9a-f]{6}", cleaned):
        raise DraftValidationError(
            "Color must be a six-digit hex value such as `#5865F2`, "
            "a common color name, or blank."
        )
    return int(cleaned, 16)


def format_color(value: int | None) -> str:
    return "" if value is None else f"#{value:06X}"


def parse_timestamp(value: str) -> datetime | None:
    cleaned = optional_text(value)
    if not cleaned or cleaned.lower() in {"none", "clear", "off"}:
        return None
    if cleaned.lower() == "now":
        return datetime.now(timezone.utc)

    normalized = cleaned.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise DraftValidationError(
            "Timestamp must be `now` or ISO format, such as "
            "`2026-07-25T15:30:00-05:00`."
        ) from exc

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def format_timestamp(value: datetime | None) -> str:
    return "" if value is None else value.isoformat()


def parse_inline(value: str) -> bool:
    cleaned = optional_text(value).lower()
    if cleaned in {"yes", "y", "true", "1", "inline"}:
        return True
    if cleaned in {"no", "n", "false", "0", "block", "full"}:
        return False
    raise DraftValidationError("Inline must be `yes` or `no`.")


def parse_mention_mode(value: str) -> str:
    cleaned = re.sub(r"[\s+&]+", "_", optional_text(value).lower())
    aliases = {
        "": "none",
        "off": "none",
        "no": "none",
        "none": "none",
        "user": "users",
        "users": "users",
        "users_only": "users",
        "roles": "users_roles",
        "user_roles": "users_roles",
        "users_roles": "users_roles",
        "users_and_roles": "users_roles",
        "on": "all",
        "yes": "all",
        "all": "all",
        "everyone": "all",
    }
    try:
        return aliases[cleaned]
    except KeyError as exc:
        raise DraftValidationError(
            "Allowed mentions must be `none`, `users`, `users + roles`, or `all`."
        ) from exc


def parse_message_link(value: str) -> tuple[int, int, int]:
    cleaned = optional_text(value).strip("<>")
    match = MESSAGE_LINK_PATTERN.fullmatch(cleaned)
    if not match:
        raise DraftValidationError(
            "That is not a valid Discord message link. Use Copy Message Link in Discord."
        )
    return (
        int(match.group("guild")),
        int(match.group("channel")),
        int(match.group("message")),
    )


def truncate_component_label(value: str, limit: int = 100) -> str:
    cleaned = value.replace("\n", " ").strip()
    if len(cleaned) <= limit:
        return cleaned
    return f"{cleaned[: limit - 1]}…"


@dataclass(slots=True)
class EmbedFieldDraft:
    name: str
    value: str
    inline: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EmbedFieldDraft:
        return cls(
            name=str(data.get("name", "")),
            value=str(data.get("value", "")),
            inline=bool(data.get("inline", False)),
        )

    def validate(self) -> None:
        if not self.name:
            raise DraftValidationError("Field names cannot be empty.")
        if not self.value:
            raise DraftValidationError("Field values cannot be empty.")
        _require_length(self.name, 256, "Field name")
        _require_length(self.value, 1024, "Field value")


@dataclass(slots=True)
class LinkButtonDraft:
    label: str
    url: str
    emoji: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LinkButtonDraft:
        return cls(
            label=str(data.get("label", "")),
            url=str(data.get("url", "")),
            emoji=str(data.get("emoji", "")),
        )

    def validate(self) -> None:
        if not self.label and not self.emoji:
            raise DraftValidationError(
                "A link button needs a label, an emoji, or both."
            )
        _require_length(self.label, 80, "Link-button label")
        validate_http_url(self.url, "Link-button URL")
        if not self.url:
            raise DraftValidationError("Link-button URL cannot be empty.")

    def to_discord_button(self, row: int | None = None) -> discord.ui.Button:
        emoji: str | discord.PartialEmoji | None = self.emoji or None
        if self.emoji.startswith("<") and self.emoji.endswith(">"):
            emoji = discord.PartialEmoji.from_str(self.emoji)

        return discord.ui.Button(
            style=discord.ButtonStyle.link,
            label=self.label or None,
            url=self.url,
            emoji=emoji,
            row=row,
        )


@dataclass(slots=True)
class EmbedDraft:
    content: str = ""
    mention_mode: str = "none"
    title: str = ""
    description: str = ""
    title_url: str = ""
    color: int | None = None
    timestamp: datetime | None = None
    author_name: str = ""
    author_url: str = ""
    author_icon_url: str = ""
    footer_text: str = ""
    footer_icon_url: str = ""
    thumbnail_url: str = ""
    image_url: str = ""
    fields: list[EmbedFieldDraft] = field(default_factory=list)
    link_buttons: list[LinkButtonDraft] = field(default_factory=list)

    def clone(self) -> EmbedDraft:
        return copy.deepcopy(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EmbedDraft:
        timestamp_value = data.get("timestamp")
        timestamp = None
        if timestamp_value:
            try:
                timestamp = datetime.fromisoformat(
                    str(timestamp_value).replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise DraftValidationError(
                    "A saved template has an invalid timestamp."
                ) from exc
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)

        color_value = data.get("color")
        color = int(color_value) if color_value is not None else None

        draft = cls(
            content=str(data.get("content", "")),
            mention_mode=str(data.get("mention_mode", "none")),
            title=str(data.get("title", "")),
            description=str(data.get("description", "")),
            title_url=str(data.get("title_url", "")),
            color=color,
            timestamp=timestamp,
            author_name=str(data.get("author_name", "")),
            author_url=str(data.get("author_url", "")),
            author_icon_url=str(data.get("author_icon_url", "")),
            footer_text=str(data.get("footer_text", "")),
            footer_icon_url=str(data.get("footer_icon_url", "")),
            thumbnail_url=str(data.get("thumbnail_url", "")),
            image_url=str(data.get("image_url", "")),
            fields=[
                EmbedFieldDraft.from_dict(item)
                for item in data.get("fields", [])
                if isinstance(item, dict)
            ],
            link_buttons=[
                LinkButtonDraft.from_dict(item)
                for item in data.get("link_buttons", [])
                if isinstance(item, dict)
            ],
        )
        draft.validate()
        return draft

    @classmethod
    def from_message(cls, message: discord.Message) -> EmbedDraft:
        if len(message.embeds) != 1:
            raise DraftValidationError(
                "The source message must contain exactly one embed."
            )
        if message.attachments:
            raise DraftValidationError(
                "Messages with file attachments cannot currently be loaded, "
                "because moving them could break attachment-based images."
            )

        source = message.embeds[0]
        buttons: list[LinkButtonDraft] = []
        for row in message.components:
            for component in row.children:
                if (
                    component.type is not discord.ComponentType.button
                    or component.style is not discord.ButtonStyle.link
                ):
                    raise DraftValidationError(
                        "This message contains interactive components that are not link "
                        "buttons, so editing it could break another feature."
                    )
                buttons.append(
                    LinkButtonDraft(
                        label=component.label or "",
                        url=component.url or "",
                        emoji=str(component.emoji) if component.emoji else "",
                    )
                )

        draft = cls(
            content=message.content or "",
            mention_mode="none",
            title=source.title or "",
            description=source.description or "",
            title_url=source.url or "",
            color=source.color.value if source.color else None,
            timestamp=source.timestamp,
            author_name=getattr(source.author, "name", None) or "",
            author_url=getattr(source.author, "url", None) or "",
            author_icon_url=getattr(source.author, "icon_url", None) or "",
            footer_text=getattr(source.footer, "text", None) or "",
            footer_icon_url=getattr(source.footer, "icon_url", None) or "",
            thumbnail_url=getattr(source.thumbnail, "url", None) or "",
            image_url=getattr(source.image, "url", None) or "",
            fields=[
                EmbedFieldDraft(
                    name=item.name,
                    value=item.value,
                    inline=item.inline,
                )
                for item in source.fields
            ],
            link_buttons=buttons,
        )
        draft.validate()
        return draft

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["timestamp"] = self.timestamp.isoformat() if self.timestamp else None
        return data

    @property
    def embed_character_count(self) -> int:
        return sum(
            [
                len(self.title),
                len(self.description),
                len(self.author_name),
                len(self.footer_text),
                *(len(item.name) + len(item.value) for item in self.fields),
            ]
        )

    @property
    def has_embed(self) -> bool:
        return any(
            (
                self.title,
                self.description,
                self.author_name,
                self.footer_text,
                self.thumbnail_url,
                self.image_url,
                self.fields,
                self.timestamp,
            )
        )

    def validate(self) -> None:
        _require_length(self.content, 2000, "Message content")
        _require_length(self.title, 256, "Embed title")
        _require_length(self.description, 4096, "Embed description")
        _require_length(self.author_name, 256, "Author name")
        _require_length(self.footer_text, 2048, "Footer text")

        if self.color is not None and not 0 <= self.color <= 0xFFFFFF:
            raise DraftValidationError(
                "Embed color must be between #000000 and #FFFFFF."
            )
        if self.timestamp is not None and self.timestamp.tzinfo is None:
            raise DraftValidationError("Embed timestamps must include a timezone.")

        if self.title_url and not self.title:
            raise DraftValidationError("Add a title before adding a title URL.")
        if (self.author_url or self.author_icon_url) and not self.author_name:
            raise DraftValidationError(
                "Add an author name before adding an author URL or icon."
            )
        if self.footer_icon_url and not self.footer_text:
            raise DraftValidationError("Add footer text before adding a footer icon.")

        validate_http_url(self.title_url, "Title URL")
        validate_http_url(self.author_url, "Author URL")
        validate_http_url(self.author_icon_url, "Author icon URL")
        validate_http_url(self.footer_icon_url, "Footer icon URL")
        validate_http_url(self.thumbnail_url, "Thumbnail URL")
        validate_http_url(self.image_url, "Image URL")

        if len(self.fields) > MAX_FIELDS:
            raise DraftValidationError(
                f"An embed can contain at most {MAX_FIELDS} fields."
            )
        for item in self.fields:
            item.validate()

        if self.embed_character_count > MAX_EMBED_CHARACTERS:
            raise DraftValidationError(
                f"Embed text is {self.embed_character_count:,} characters; "
                f"Discord allows {MAX_EMBED_CHARACTERS:,} total."
            )

        if len(self.link_buttons) > MAX_LINK_BUTTONS:
            raise DraftValidationError(
                f"A message can contain at most {MAX_LINK_BUTTONS} link buttons."
            )
        for item in self.link_buttons:
            item.validate()

        if self.mention_mode not in MENTION_MODE_LABELS:
            raise DraftValidationError("The saved mention setting is invalid.")

    def build_embed(self) -> discord.Embed | None:
        self.validate()
        if not self.has_embed:
            return None

        embed = discord.Embed(
            title=self.title or None,
            description=self.description or None,
            url=self.title_url or None,
            colour=self.color,
            timestamp=self.timestamp,
        )
        if self.author_name:
            embed.set_author(
                name=self.author_name,
                url=self.author_url or None,
                icon_url=self.author_icon_url or None,
            )
        if self.footer_text:
            embed.set_footer(
                text=self.footer_text,
                icon_url=self.footer_icon_url or None,
            )
        if self.thumbnail_url:
            embed.set_thumbnail(url=self.thumbnail_url)
        if self.image_url:
            embed.set_image(url=self.image_url)
        for item in self.fields:
            embed.add_field(name=item.name, value=item.value, inline=item.inline)
        return embed

    def build_link_view(self) -> discord.ui.View | None:
        self.validate()
        if not self.link_buttons:
            return None

        view = discord.ui.View(timeout=None)
        for index, item in enumerate(self.link_buttons):
            view.add_item(item.to_discord_button(row=index // 5))
        return view

    def allowed_mentions(self) -> discord.AllowedMentions:
        if self.mention_mode == "users":
            return discord.AllowedMentions(
                everyone=False,
                users=True,
                roles=False,
                replied_user=False,
            )
        if self.mention_mode == "users_roles":
            return discord.AllowedMentions(
                everyone=False,
                users=True,
                roles=True,
                replied_user=False,
            )
        if self.mention_mode == "all":
            return discord.AllowedMentions(
                everyone=True,
                users=True,
                roles=True,
                replied_user=False,
            )
        return discord.AllowedMentions.none()

    def send_kwargs(self) -> dict[str, Any]:
        self.validate()
        if not self.has_embed:
            raise DraftValidationError(
                "Add at least one visible embed element before publishing."
            )
        return {
            "content": self.content or None,
            "embed": self.build_embed(),
            "view": self.build_link_view(),
            "allowed_mentions": self.allowed_mentions(),
        }

    def preview_embed(self) -> discord.Embed:
        embed = self.build_embed()
        if embed is not None:
            return embed
        return discord.Embed(
            description="*Your embed is currently empty. Use the editor buttons below.*",
            colour=discord.Colour.dark_grey(),
        )

    def preview_content(self) -> str:
        if self.content:
            return self.content
        return (
            "### Embed Builder\n"
            f"-# Mentions: {MENTION_MODE_LABELS[self.mention_mode]} • "
            f"Fields: {len(self.fields)} • Links: {len(self.link_buttons)}"
        )


@dataclass(slots=True)
class SourceMessage:
    guild_id: int
    channel_id: int
    message_id: int
    fingerprint: str
    jump_url: str


def message_fingerprint(message: discord.Message) -> str:
    payload = {
        "content": message.content,
        "embeds": [embed.to_dict() for embed in message.embeds],
        "components": [row.to_dict() for row in message.components],
        "attachments": [
            {
                "id": item.id,
                "filename": item.filename,
                "size": item.size,
            }
            for item in message.attachments
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class TemplateStore:
    def __init__(
        self,
        path: Path,
        *,
        max_templates: int = MAX_TEMPLATES,
    ) -> None:
        self.path = path
        self.max_templates = max_templates
        self._lock = asyncio.Lock()

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "guilds": {}}

        try:
            raw = self.path.read_text(encoding="utf-8")
            if not raw.strip():
                return {"version": 1, "guilds": {}}
            data = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            raise TemplateStoreError(
                "The embed template file could not be read. Check the bot logs."
            ) from exc

        if not isinstance(data, dict) or not isinstance(data.get("guilds", {}), dict):
            raise TemplateStoreError("The embed template file has an invalid format.")
        data.setdefault("version", 1)
        data.setdefault("guilds", {})
        return data

    def _write(self, data: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(f"{self.path.suffix}.tmp")
            temporary.write_text(
                json.dumps(data, indent=4, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(temporary, self.path)
        except OSError as exc:
            raise TemplateStoreError(
                "The embed template file could not be saved. Check the bot logs."
            ) from exc

    @staticmethod
    def _validate_name(name: str) -> str:
        cleaned = " ".join(optional_text(name).split())
        if not cleaned:
            raise TemplateStoreError("Template name cannot be empty.")
        if len(cleaned) > MAX_TEMPLATE_NAME:
            raise TemplateStoreError(
                f"Template names cannot exceed {MAX_TEMPLATE_NAME} characters."
            )
        if any(ord(character) < 32 for character in cleaned):
            raise TemplateStoreError(
                "Template names cannot contain control characters."
            )
        return cleaned

    @staticmethod
    def _find_name(templates: dict[str, Any], requested: str) -> str | None:
        folded = requested.casefold()
        return next((name for name in templates if name.casefold() == folded), None)

    async def list(self, guild_id: int) -> dict[str, dict[str, Any]]:
        async with self._lock:
            data = self._read()
            templates = data["guilds"].get(str(guild_id), {})
            if not isinstance(templates, dict):
                raise TemplateStoreError("This server's saved templates are invalid.")
            return {
                name: copy.deepcopy(value)
                for name, value in sorted(
                    templates.items(),
                    key=lambda item: item[0].casefold(),
                )
                if isinstance(name, str) and isinstance(value, dict)
            }

    async def save(
        self,
        guild_id: int,
        name: str,
        draft: EmbedDraft,
        *,
        overwrite: bool = False,
    ) -> str:
        clean_name = self._validate_name(name)
        draft.validate()
        async with self._lock:
            data = self._read()
            templates = data["guilds"].setdefault(str(guild_id), {})
            existing = self._find_name(templates, clean_name)
            if existing and not overwrite:
                raise TemplateExistsError(
                    f"A template named `{existing}` already exists."
                )
            if not existing and len(templates) >= self.max_templates:
                raise TemplateLimitError(
                    f"This server already has the maximum of "
                    f"{self.max_templates} templates."
                )

            if existing and existing != clean_name:
                del templates[existing]
            templates[clean_name] = draft.to_dict()
            self._write(data)
            return clean_name

    async def delete(self, guild_id: int, name: str) -> str:
        clean_name = self._validate_name(name)
        async with self._lock:
            data = self._read()
            templates = data["guilds"].get(str(guild_id), {})
            existing = self._find_name(templates, clean_name)
            if not existing:
                raise TemplateStoreError(f"Template `{clean_name}` no longer exists.")
            del templates[existing]
            self._write(data)
            return existing
