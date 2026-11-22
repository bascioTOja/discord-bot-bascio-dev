import logging

import discord

from dataclasses import dataclass
from typing import Optional
from discord.ext import commands
from pathlib import Path

import db
from config import Config

COGS_DIR = Path(__file__).resolve().parent / "cogs"

logger = logging.getLogger(__name__)

@dataclass
class Channels:
    announce: Optional[discord.abc.Messageable] = None
    debug: Optional[discord.abc.Messageable] = None

class BotApp(commands.Bot):
    def __init__(self, config: Config):
        super().__init__(command_prefix="/", intents=discord.Intents.all())

        self.config = config
        self.db = db.Database(config.db_path)
        self.channels = Channels()
        logger.info("BotApp initialized")

    async def setup_hook(self):
        await self.load_cogs()
        await self.tree.sync()
        logger.info("Synced application commands (global)")

    async def load_cogs(self) -> None:
        cogs = [f"cogs.{path.stem}" for path in sorted(COGS_DIR.glob("*.py")) if path.name != "__init__.py"]

        for cog in cogs:
            try:
                await self.load_extension(cog)
                logger.info("Loaded '%s' extension", cog)
            except Exception as e:
                logger.error("Failed to load '%s' extension: %s", cog, e)

    async def on_ready(self):
        logger.info(f"Logged in as {self.user}")

        self.channels.announce = self.get_channel(self.config.announce_channel_id)
        logger.info(
            "Channels resolved: announce=%s",
            getattr(self.channels.announce, "id", None),
        )
