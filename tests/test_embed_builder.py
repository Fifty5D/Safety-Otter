import importlib
import sys
import tempfile
import types
import unittest
from datetime import timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

models = importlib.import_module("bot-cogs._embed_models")
views = importlib.import_module("bot-cogs._embed_views")

DraftValidationError = models.DraftValidationError
EmbedDraft = models.EmbedDraft
EmbedFieldDraft = models.EmbedFieldDraft
LinkButtonDraft = models.LinkButtonDraft
TemplateExistsError = models.TemplateExistsError
TemplateLimitError = models.TemplateLimitError
TemplateStore = models.TemplateStore


class EmbedDraftTests(unittest.IsolatedAsyncioTestCase):
    def test_color_parsing(self) -> None:
        self.assertEqual(models.parse_color("#5865F2"), 0x5865F2)
        self.assertEqual(models.parse_color("blurple"), 0x5865F2)
        self.assertIsNone(models.parse_color(""))
        with self.assertRaises(DraftValidationError):
            models.parse_color("#12345")

    def test_timestamp_parsing(self) -> None:
        parsed = models.parse_timestamp("2026-07-25T15:30:00-05:00")
        self.assertIsNotNone(parsed)
        self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(parsed.utcoffset().total_seconds(), -5 * 60 * 60)

        assumed_utc = models.parse_timestamp("2026-07-25T15:30:00")
        self.assertEqual(assumed_utc.tzinfo, timezone.utc)
        with self.assertRaises(DraftValidationError):
            models.parse_timestamp("sometime tomorrow")

    def test_message_link_parsing(self) -> None:
        self.assertEqual(
            models.parse_message_link("https://discord.com/channels/111/222/333"),
            (111, 222, 333),
        )
        self.assertEqual(
            models.parse_message_link(
                "<https://canary.discordapp.com/channels/111/222/333>"
            ),
            (111, 222, 333),
        )
        with self.assertRaises(DraftValidationError):
            models.parse_message_link("333")

    async def test_full_draft_round_trip_and_discord_payload(self) -> None:
        draft = EmbedDraft(
            content="<@123> Announcement",
            mention_mode="users",
            title="Safety update",
            description="Everything is working.",
            title_url="https://example.com/details",
            color=0x5865F2,
            timestamp=models.parse_timestamp("2026-07-25T15:30:00-05:00"),
            author_name="Safety Otter",
            author_url="https://example.com",
            author_icon_url="https://example.com/author.png",
            footer_text="Stay safe",
            footer_icon_url="https://example.com/footer.png",
            thumbnail_url="https://example.com/thumb.png",
            image_url="https://example.com/image.png",
            fields=[
                EmbedFieldDraft("Location", "Warehouse", True),
                EmbedFieldDraft("Status", "Open", False),
            ],
            link_buttons=[
                LinkButtonDraft("Details", "https://example.com/details", "🔗")
            ],
        )

        draft.validate()
        restored = EmbedDraft.from_dict(draft.to_dict())
        self.assertEqual(restored.to_dict(), draft.to_dict())

        embed = restored.build_embed()
        self.assertEqual(embed.title, "Safety update")
        self.assertEqual(len(embed.fields), 2)
        self.assertEqual(embed.colour.value, 0x5865F2)

        link_view = restored.build_link_view()
        self.assertEqual(len(link_view.children), 1)
        self.assertEqual(link_view.children[0].url, "https://example.com/details")

        allowed_mentions = restored.allowed_mentions()
        self.assertTrue(allowed_mentions.users)
        self.assertFalse(allowed_mentions.roles)
        link_view.stop()

    def test_discord_limits_are_enforced(self) -> None:
        with self.assertRaises(DraftValidationError):
            EmbedDraft(title="x" * 257).validate()
        with self.assertRaises(DraftValidationError):
            EmbedDraft(
                title="x" * 256,
                description="y" * 4096,
                footer_text="z" * 1649,
            ).validate()
        with self.assertRaises(DraftValidationError):
            EmbedDraft(
                fields=[EmbedFieldDraft(str(index), "value") for index in range(26)]
            ).validate()
        with self.assertRaises(DraftValidationError):
            EmbedDraft(
                link_buttons=[LinkButtonDraft("Bad", "javascript:alert(1)")]
            ).validate()

    def test_dependencies_are_enforced(self) -> None:
        with self.assertRaises(DraftValidationError):
            EmbedDraft(title_url="https://example.com").validate()
        with self.assertRaises(DraftValidationError):
            EmbedDraft(author_icon_url="https://example.com/icon.png").validate()
        with self.assertRaises(DraftValidationError):
            EmbedDraft(footer_icon_url="https://example.com/icon.png").validate()
        with self.assertRaises(DraftValidationError):
            EmbedDraft().send_kwargs()

    def test_mention_modes(self) -> None:
        self.assertEqual(models.parse_mention_mode("users + roles"), "users_roles")
        self.assertEqual(models.parse_mention_mode("OFF"), "none")
        self.assertEqual(models.parse_mention_mode("everyone"), "all")
        with self.assertRaises(DraftValidationError):
            models.parse_mention_mode("sometimes")


class TemplateStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_directory.name) / "embed_templates.json"
        self.store = TemplateStore(self.path, max_templates=2)
        self.draft = EmbedDraft(title="Saved embed")

    async def asyncTearDown(self) -> None:
        self.temp_directory.cleanup()

    async def test_template_lifecycle_and_case_insensitive_names(self) -> None:
        saved_name = await self.store.save(123, "  Daily   Update  ", self.draft)
        self.assertEqual(saved_name, "Daily Update")

        templates = await self.store.list(123)
        self.assertEqual(list(templates), ["Daily Update"])
        self.assertEqual(
            EmbedDraft.from_dict(templates["Daily Update"]).title,
            "Saved embed",
        )

        with self.assertRaises(TemplateExistsError):
            await self.store.save(123, "daily update", self.draft)

        replacement = EmbedDraft(title="Replacement")
        await self.store.save(123, "DAILY UPDATE", replacement, overwrite=True)
        templates = await self.store.list(123)
        self.assertEqual(list(templates), ["DAILY UPDATE"])
        self.assertEqual(
            EmbedDraft.from_dict(templates["DAILY UPDATE"]).title,
            "Replacement",
        )

        deleted = await self.store.delete(123, "daily update")
        self.assertEqual(deleted, "DAILY UPDATE")
        self.assertEqual(await self.store.list(123), {})

    async def test_template_limit_is_per_guild(self) -> None:
        await self.store.save(123, "One", self.draft)
        await self.store.save(123, "Two", self.draft)
        with self.assertRaises(TemplateLimitError):
            await self.store.save(123, "Three", self.draft)

        await self.store.save(456, "Other Guild", self.draft)
        self.assertEqual(len(await self.store.list(456)), 1)


class ExtensionTests(unittest.IsolatedAsyncioTestCase):
    async def test_extension_loads_and_registers_embed_command(self) -> None:
        guild_id = 123456789012345678
        fake_secret = types.SimpleNamespace(GUILD_ID=guild_id, TOKEN="unused")
        bot = commands.Bot(command_prefix="-", intents=discord.Intents.none())
        bot.cogsReady = {"embed_builder": False}

        try:
            with patch.dict(sys.modules, {"secret": fake_secret}):
                await bot.load_extension("bot-cogs.embed_builder")

            self.assertIn("EmbedBuilder", bot.cogs)
            self.assertTrue(bot.cogsReady["embed_builder"])
            guild_commands = bot.tree.get_commands(guild=discord.Object(guild_id))
            self.assertEqual([command.name for command in guild_commands], ["embed"])
            self.assertEqual(
                [parameter.name for parameter in guild_commands[0].parameters],
                ["message_link"],
            )
        finally:
            await bot.close()

    async def test_editor_layout_fits_discord_component_limits(self) -> None:
        bot = commands.Bot(command_prefix="-", intents=discord.Intents.none())
        with tempfile.TemporaryDirectory() as directory:
            store = TemplateStore(Path(directory) / "templates.json")
            editor = views.EmbedBuilderView(
                bot=bot,
                owner_id=1,
                guild_id=2,
                template_store=store,
            )
            try:
                self.assertEqual(len(editor.children), 14)
                rows: dict[int, int] = {}
                for child in editor.children:
                    rows[child.row] = rows.get(child.row, 0) + 1
                self.assertTrue(all(count <= 5 for count in rows.values()))
                self.assertTrue(editor.update_original.disabled)
                self.assertTrue(editor.move_original.disabled)

                editor.draft.description = "x" * 4096
                main_modal = views.MainModal(editor)
                self.assertEqual(len(main_modal.children), 4)
                self.assertEqual(len(main_modal.description.default), 4000)
                self.assertEqual(len(main_modal.description_ending.default), 96)
            finally:
                editor.stop()
                await bot.close()

    async def test_field_manager_moves_selected_field_to_top_and_bottom(self) -> None:
        bot = commands.Bot(command_prefix="-", intents=discord.Intents.none())
        with tempfile.TemporaryDirectory() as directory:
            store = TemplateStore(Path(directory) / "templates.json")
            editor = views.EmbedBuilderView(
                bot=bot,
                owner_id=1,
                guild_id=2,
                template_store=store,
                draft=EmbedDraft(
                    fields=[
                        EmbedFieldDraft("First", "1"),
                        EmbedFieldDraft("Second", "2"),
                        EmbedFieldDraft("Third", "3"),
                    ]
                ),
            )
            manager = views.FieldManagerView(editor)
            interaction = MagicMock()
            interaction.response.defer = AsyncMock()

            try:
                manager.selected_index = 1
                manager.sync_controls()
                self.assertFalse(manager.move_to_top.disabled)
                self.assertFalse(manager.move_to_bottom.disabled)

                await manager._move_to(interaction, 0)
                manager.sync_controls()
                self.assertEqual(
                    [field.name for field in editor.draft.fields],
                    ["Second", "First", "Third"],
                )
                self.assertEqual(manager.selected_index, 0)
                self.assertTrue(manager.move_to_top.disabled)

                await manager._move_to(interaction, 2)
                manager.sync_controls()
                self.assertEqual(
                    [field.name for field in editor.draft.fields],
                    ["First", "Third", "Second"],
                )
                self.assertEqual(manager.selected_index, 2)
                self.assertTrue(manager.move_to_bottom.disabled)

                row_counts: dict[int, int] = {}
                for child in manager.children:
                    row_counts[child.row] = row_counts.get(child.row, 0) + 1
                self.assertTrue(all(count <= 5 for count in row_counts.values()))
            finally:
                manager.stop()
                editor.stop()
                await bot.close()


if __name__ == "__main__":
    unittest.main()
