# Safety Otter

Safety Otter is a private Discord bot used by Fifty5D.

## Setup

Install the dependencies:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create `secret.py` in the repository root:

```python
TOKEN = "bot token goes here"
GUILD_ID = 123456789012345678
```

Run the bot:

```powershell
python main.py
```

## Embed builder

Run `/embed` to open a private, interactive embed editor. Only members with
the Nummer role configured in `constants/constants.py` can open or operate it.

The editor supports:

- Title, description, title URL, color, and timestamp
- Author name, URL, and icon
- Footer text and icon
- Thumbnail and full-size image URLs
- Up to 25 reorderable fields
- Optional message text with controlled user, role, and `@everyone` mentions
- Up to 25 reorderable link buttons
- Up to 25 reusable templates per Discord server
- Publishing to a selected channel

To work with an existing embed, copy the Discord message link and provide it
in the optional `message_link` field of `/embed`. The source message must have
been posted by Safety Otter and contain exactly one embed. Once loaded, the
editor can:

- Update the original message
- Duplicate it into another channel
- Move it by posting the new copy and then deleting the original

Templates are stored at runtime in `data/embed_templates.json`.

Safety Otter needs **View Channel**, **Read Message History**, **Send
Messages**, and **Embed Links** in the channels where the builder is used.
