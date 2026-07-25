import os, re, asyncio, discord, json, datetime, logging, random
import pytz # type: ignore

from discord.ext import commands  # type: ignore
from random import randint

import logger
log = logging.getLogger("SafetyOtter")

if not os.path.exists("./secret.py"):
    with open("secret.py", "w") as f:
        f.write("")
    log.critical("No secret.py file found!\nFile is created and must be filled in; read README\nExiting program")
    exit()

import secret

from constants.config import*
from constants.constants import*
GUILD = discord.Object(id=secret.GUILD_ID)  # replace with your guild id

# Set up directories
def setupDirectory(dirName: str) -> None:
    if not os.path.exists(dirName):
        # log.info(f"Creating directory '{dirName}'")
        os.mkdir(dirName)

usedDirectories = ("data", "tmp")
for directory in usedDirectories:
    setupDirectory(directory)


# Set up data JSON files
def setupJSONDataFile(filename: str, dump: list | dict) -> None:
    if not os.path.exists(filename):
        # log.info(f"Creating data file '{filename}'")
        with open(filename, "w") as f:
            json.dump(dump, f, indent=4)

COGS = [cog[:-3] for cog in os.listdir("cogs/") if cog.endswith(".py")]
INTENTS = discord.Intents.all()
UTC = pytz.utc

class SafetyOtter(commands.Bot):
    """Safety Otter bot."""
    def __init__(self, *, intents: discord.Intents) -> None:
        super().__init__(
            command_prefix=COMMAND_PREFIX,
            intents=intents,
            activity=discord.Activity(  # 🐍
                type=discord.ActivityType.watching,
                name="you"
            ),
            status=discord.Status.online
        )
        self.cogsReady = {cog: False for cog in COGS}

    async def setup_hook(self) -> None:
        for cog in COGS:
            await client.load_extension(f"cogs.{cog}")
        self.tree.copy_global_to(guild=GUILD)  # This copies the global commands over to your guild.
        await self.tree.sync(guild=GUILD)

client = SafetyOtter(intents=INTENTS)

@client.event
async def on_ready() -> None:
    while not all(client.cogsReady.values()):
        await asyncio.sleep(1)

    log.info(f"Bot Ready! Logged in as {client.user}")

@client.event
async def on_message(message: discord.Message) -> None:
    return

@client.command()
@commands.has_any_role(NUMMER)
async def reload(ctx: commands.Context) -> None:
    """Reload bot cogs."""
    log.info(f"{ctx.author.id} [{ctx.author.display_name}] Reloading bot cogs")
    for cog in COGS:
        await client.reload_extension(f"cogs.{cog}")

    try:
        log.debug(f"Syncing guild: {await client.tree.sync(guild=GUILD)}")
        log.debug(f"Syncing global: {await client.tree.sync()}")
    except Exception as e:
        log.exception(f"Error syncing commands: {e}")

    await ctx.send("Cogs reloaded!")


@client.command()
@commands.has_any_role(NUMMER)
async def stop(ctx: commands.Context) -> None:
    """Stops bot."""
    await client.close()


if __name__ == "__main__":
    log.info("Bot starting")
    try:
        formatter = log.handlers[0].formatter if log.handlers and log.handlers[0].formatter else logging.Formatter()
        client.run(secret.TOKEN, log_formatter=formatter, log_level=logging.INFO)
    except Exception as e:
        log.exception(e)
    finally:
        log.info("Bot stopped")