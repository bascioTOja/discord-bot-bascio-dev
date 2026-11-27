import re
import time
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import quote

import discord
from discord import app_commands, ui
from discord.ext import commands

from api_client import request
from bot_app import BotApp
from exceptions.api_error import ApiError

SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")
CUSTOM_SLUG_MAX = 64
NEW_SLUG_MAX = 200
VIEW_TIMEOUT = 600
PAGE_SIZE = 10
SELECT_LIMIT = 25
AUTOCOMPLETE_TIMEOUT = 2.5
LIST_CACHE_TTL = 30.0

COLOUR_PANEL = discord.Colour.blurple()
COLOUR_CREATED = discord.Colour.green()
COLOUR_UPDATED = discord.Colour.orange()
COLOUR_DELETED = discord.Colour.red()

Link = dict[str, Any]


# ---------------------------------------------------------------- helpers

def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _normalize_url(url: str) -> str:
    url = (url or "").strip()
    if url and "://" not in url:
        url = f"https://{url}"
    return url


def _validate_slug(slug: str, max_length: int = CUSTOM_SLUG_MAX) -> None:
    if len(slug) > max_length or not SLUG_RE.match(slug):
        raise ApiError(f"Invalid slug. Use 1-{max_length} letters, digits, `-` or `_`.")


def _timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        return "—"
    try:
        return discord.utils.format_dt(datetime.fromisoformat(value), "R")
    except ValueError:
        return value


def _sorted_newest(links: list[Link]) -> list[Link]:
    return sorted(links, key=lambda link: str(link.get("created_at") or ""), reverse=True)


# ---------------------------------------------------------------- API service

class ShortUrlApi:
    """Thin wrapper around the tiny_url endpoints for a single Discord user."""

    _list_cache: ClassVar[dict[int, tuple[float, list[Link], int]]] = {}

    def __init__(self, bot: BotApp, user_id: int) -> None:
        self.base_url = bot.config.api_base_url
        self.user_id = user_id
        self.token = bot.db.get_token(str(user_id))

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    @staticmethod
    def _slug_path(slug: str) -> str:
        return quote(slug, safe="")

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        if not self.token:
            raise ApiError("Register your API token first with `/token_register`.")
        return await request(method, self._url(path), auth_token=self.token, **kwargs)

    def _invalidate(self) -> None:
        self._list_cache.pop(self.user_id, None)

    def qr_url(self, slug: str) -> str:
        return self._url(f"/r/{self._slug_path(slug)}.png")

    async def list(self, **kwargs: Any) -> tuple[list[Link], int]:
        data = await self._request("GET", "/urls", expected="dict", **kwargs)
        links = [link for link in data.get("links") or [] if isinstance(link, dict) and link.get("slug")]
        links = _sorted_newest(links)
        total = data.get("total") if isinstance(data.get("total"), int) else len(links)
        self._list_cache[self.user_id] = (time.monotonic(), links, total)
        return links, total

    async def cached_list(self, **kwargs: Any) -> list[Link]:
        cached = self._list_cache.get(self.user_id)
        if cached and time.monotonic() - cached[0] < LIST_CACHE_TTL:
            return cached[1]
        links, _ = await self.list(**kwargs)
        return links

    async def suggest(self, prefix: str = "", count: int = 5, **kwargs: Any) -> list[str]:
        params = {"prefix": prefix[:64], "count": max(1, min(count, 20))}
        data = await self._request("GET", "/urls/suggestions", params=params, expected="dict", **kwargs)
        return [str(slug) for slug in data.get("slugs") or []]

    async def _with_suggestions(self, error: ApiError, slug: str) -> ApiError:
        if error.status_code != 409:
            return error
        try:
            free = await self.suggest(prefix=slug, count=5)
        except ApiError:
            return error
        if free:
            error.message = f"Slug `{slug}` is taken. Free suggestions: " + ", ".join(f"`{s}`" for s in free)
            error.details = None
        return error

    async def create(self, destination_url: str, custom_slug: str | None = None) -> Link:
        destination_url = _normalize_url(destination_url)
        if not destination_url:
            raise ApiError("Destination URL is required.")
        payload: dict[str, object] = {"destination_url": destination_url}
        if custom_slug:
            _validate_slug(custom_slug)
            payload["custom_slug"] = custom_slug
        try:
            link = await self._request("POST", "/urls", json=payload, expected="dict")
        except ApiError as e:
            raise await self._with_suggestions(e, custom_slug) if custom_slug else e
        self._invalidate()
        return link

    async def update(self, slug: str, destination_url: str) -> Link:
        destination_url = _normalize_url(destination_url)
        if not destination_url:
            raise ApiError("Destination URL is required.")
        link = await self._request("PUT", f"/urls/{self._slug_path(slug)}", json={"destination_url": destination_url}, expected="dict")
        self._invalidate()
        return link

    async def change_slug(self, slug: str, new_slug: str) -> Link:
        _validate_slug(new_slug, NEW_SLUG_MAX)
        try:
            link = await self._request("PATCH", f"/urls/{self._slug_path(slug)}/slug", json={"new_slug": new_slug}, expected="dict")
        except ApiError as e:
            raise await self._with_suggestions(e, new_slug)
        self._invalidate()
        return link

    async def edit(self, link: Link, destination_url: str | None, new_slug: str | None) -> tuple[Link, bool]:
        """Apply destination and/or slug change. Returns (link, changed)."""
        slug = str(link["slug"])
        changed = False
        destination_url = _normalize_url(destination_url or "")
        if destination_url and destination_url != link.get("destination_url"):
            link = await self.update(slug, destination_url)
            changed = True
        new_slug = (new_slug or "").strip()
        if new_slug and new_slug != slug:
            link = await self.change_slug(slug, new_slug)
            changed = True
        return link, changed

    async def delete(self, slug: str) -> None:
        await self._request("DELETE", f"/urls/{self._slug_path(slug)}")
        self._invalidate()


# ---------------------------------------------------------------- embeds

def link_embed(api: ShortUrlApi, link: Link, title: str, colour: discord.Colour = COLOUR_PANEL) -> discord.Embed:
    short_url = str(link.get("short_url") or "")
    slug = str(link.get("slug") or "")
    embed = discord.Embed(title=title, description=f"**{short_url}**" if short_url else None, colour=colour)
    embed.add_field(name="Destination", value=_truncate(str(link.get("destination_url") or "—"), 1024), inline=False)
    embed.add_field(name="Slug", value=f"`{slug}`")
    embed.add_field(name="Created", value=_timestamp(link.get("created_at")))
    embed.add_field(name="Updated", value=_timestamp(link.get("updated_at")))
    if slug:
        embed.set_thumbnail(url=api.qr_url(slug))
    return embed


def panel_embed(api: ShortUrlApi, links: list[Link], total: int, selected: Link | None) -> discord.Embed:
    if selected:
        embed = link_embed(api, selected, "Selected link")
        embed.set_footer(text="Update, delete or share it with the buttons below.")
        return embed

    embed = discord.Embed(title="🔗 Short URLs", colour=COLOUR_PANEL)
    if not links:
        embed.description = "You have no short links yet. Click **Shorten** to create one."
        return embed

    embed.description = f"You have **{total}** short link(s). Pick one from the menu to manage it."
    recent = "\n".join(
        f"[`{link['slug']}`]({link.get('short_url')}) → {_truncate(str(link.get('destination_url') or ''), 60)}"
        for link in links[:5]
    )
    embed.add_field(name="Recent", value=recent, inline=False)
    if len(links) > SELECT_LIMIT:
        embed.set_footer(text=f"The menu shows the {SELECT_LIMIT} newest links. Use /short_update or /short_delete for older ones.")
    return embed


def list_embed(links: list[Link], total: int, page: int) -> discord.Embed:
    pages = max(1, -(-len(links) // PAGE_SIZE))
    embed = discord.Embed(title="📋 Your short links", colour=COLOUR_PANEL)
    chunk = links[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    if not chunk:
        embed.description = "No short links found."
    else:
        embed.description = "\n".join(
            f"**{link.get('short_url')}**\n↳ {_truncate(str(link.get('destination_url') or ''), 90)}"
            for link in chunk
        )
    embed.set_footer(text=f"Page {page + 1}/{pages} • {total} link(s)")
    return embed


# ---------------------------------------------------------------- views

class OwnerView(ui.View):
    def __init__(self, api: ShortUrlApi, owner_id: int) -> None:
        super().__init__(timeout=VIEW_TIMEOUT)
        self.api = api
        self.owner_id = owner_id
        self.message: discord.Message | discord.WebhookMessage | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This panel belongs to someone else. Use `/short`.", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: ui.Item[Any]) -> None:
        if isinstance(error, ApiError):
            await error.send(interaction)
            return
        await super().on_error(interaction, error, item)

    async def on_timeout(self) -> None:
        for item in self.children:
            if hasattr(item, "disabled"):
                item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    def handoff(self, new_view: "OwnerView") -> "OwnerView":
        new_view.message = self.message
        self.stop()
        return new_view


def _button(label: str, style: discord.ButtonStyle, callback: Any, *, row: int, disabled: bool = False, emoji: str | None = None) -> ui.Button:
    button: ui.Button = ui.Button(label=label, style=style, row=row, disabled=disabled, emoji=emoji)
    button.callback = callback
    return button


async def show_panel(interaction: discord.Interaction, view: OwnerView, selected_slug: str | None = None) -> None:
    """Refresh the list from the API and render the panel on the message (interaction must be deferred)."""
    links, total = await view.api.list()
    panel = view.handoff(ShortPanelView(view.api, view.owner_id, links, total, selected_slug))
    await interaction.edit_original_response(embed=panel.embed(), view=panel)


class ShortPanelView(OwnerView):
    def __init__(self, api: ShortUrlApi, owner_id: int, links: list[Link], total: int, selected_slug: str | None = None) -> None:
        super().__init__(api, owner_id)
        self.links = links
        self.total = total
        self.selected = next((link for link in links if link.get("slug") == selected_slug), None)

        self.add_item(_button("Shorten", discord.ButtonStyle.success, self.on_shorten, row=0, emoji="➕"))
        self.add_item(_button("List", discord.ButtonStyle.secondary, self.on_list, row=0, emoji="📋", disabled=not links))
        self.add_item(_button("Refresh", discord.ButtonStyle.secondary, self.on_refresh, row=0, emoji="🔄"))

        if links:
            select: ui.Select = ui.Select(placeholder="Choose a link to manage…", row=1, options=[
                discord.SelectOption(
                    label=_truncate(str(link["slug"]), 100),
                    value=str(link["slug"])[:100],
                    description=_truncate(str(link.get("destination_url") or ""), 100) or None,
                    default=link is self.selected,
                )
                for link in links[:SELECT_LIMIT]
            ])
            select.callback = self.on_select
            self.select = select
            self.add_item(select)

        no_selection = self.selected is None
        self.add_item(_button("Update", discord.ButtonStyle.primary, self.on_update, row=2, emoji="✏️", disabled=no_selection))
        self.add_item(_button("Delete", discord.ButtonStyle.danger, self.on_delete, row=2, emoji="🗑️", disabled=no_selection))
        self.add_item(_button("Share", discord.ButtonStyle.secondary, self.on_share, row=2, emoji="📢", disabled=no_selection))
        if not no_selection:
            self.add_item(_button("Back", discord.ButtonStyle.secondary, self.on_back, row=2, emoji="↩️"))

    def embed(self) -> discord.Embed:
        return panel_embed(self.api, self.links, self.total, self.selected)

    def _rerender(self, selected_slug: str | None) -> "ShortPanelView":
        return self.handoff(ShortPanelView(self.api, self.owner_id, self.links, self.total, selected_slug))

    async def on_shorten(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ShortenModal(self))

    async def on_list(self, interaction: discord.Interaction) -> None:
        view = self.handoff(LinkListView(self.api, self.owner_id, self.links, self.total, back_to_panel=True))
        await interaction.response.edit_message(embed=view.embed(), view=view)

    async def on_refresh(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await show_panel(interaction, self, self.selected.get("slug") if self.selected else None)

    async def on_select(self, interaction: discord.Interaction) -> None:
        view = self._rerender(self.select.values[0])
        await interaction.response.edit_message(embed=view.embed(), view=view)

    async def on_back(self, interaction: discord.Interaction) -> None:
        view = self._rerender(None)
        await interaction.response.edit_message(embed=view.embed(), view=view)

    async def on_update(self, interaction: discord.Interaction) -> None:
        if self.selected:
            await interaction.response.send_modal(UpdateModal(self, self.selected))

    async def on_delete(self, interaction: discord.Interaction) -> None:
        if not self.selected:
            return
        view = self.handoff(ConfirmDeleteView(self.api, self.owner_id, self.selected, back_to_panel=True))
        await interaction.response.edit_message(embed=view.embed(), view=view)

    async def on_share(self, interaction: discord.Interaction) -> None:
        if self.selected:
            await share_link(interaction, self.selected)


async def share_link(interaction: discord.Interaction, link: Link) -> None:
    short_url = link.get("short_url")
    destination = _truncate(str(link.get("destination_url") or ""), 200)
    await interaction.response.send_message(
        f"🔗 {short_url}\n-# → <{destination}> • shared by {interaction.user.mention}",
        allowed_mentions=discord.AllowedMentions.none(),
    )


class ShareView(OwnerView):
    def __init__(self, api: ShortUrlApi, owner_id: int, link: Link) -> None:
        super().__init__(api, owner_id)
        self.link = link
        self.add_item(_button("Share", discord.ButtonStyle.secondary, self.on_share, row=0, emoji="📢"))
        if link.get("short_url"):
            self.add_item(ui.Button(label="Open", style=discord.ButtonStyle.link, url=str(link["short_url"]), row=0))

    async def on_share(self, interaction: discord.Interaction) -> None:
        await share_link(interaction, self.link)


class LinkListView(OwnerView):
    def __init__(self, api: ShortUrlApi, owner_id: int, links: list[Link], total: int, *, back_to_panel: bool, page: int = 0) -> None:
        super().__init__(api, owner_id)
        self.links = links
        self.total = total
        self.page = page
        self.back_to_panel = back_to_panel
        pages = max(1, -(-len(links) // PAGE_SIZE))

        self.add_item(_button("Prev", discord.ButtonStyle.secondary, self.on_prev, row=0, emoji="◀️", disabled=page <= 0))
        self.add_item(_button("Next", discord.ButtonStyle.secondary, self.on_next, row=0, emoji="▶️", disabled=page >= pages - 1))
        if back_to_panel:
            self.add_item(_button("Back", discord.ButtonStyle.secondary, self.on_back, row=0, emoji="↩️"))

    def embed(self) -> discord.Embed:
        return list_embed(self.links, self.total, self.page)

    async def _go(self, interaction: discord.Interaction, page: int) -> None:
        view = self.handoff(LinkListView(self.api, self.owner_id, self.links, self.total, back_to_panel=self.back_to_panel, page=page))
        await interaction.response.edit_message(embed=view.embed(), view=view)

    async def on_prev(self, interaction: discord.Interaction) -> None:
        await self._go(interaction, self.page - 1)

    async def on_next(self, interaction: discord.Interaction) -> None:
        await self._go(interaction, self.page + 1)

    async def on_back(self, interaction: discord.Interaction) -> None:
        view = self.handoff(ShortPanelView(self.api, self.owner_id, self.links, self.total))
        await interaction.response.edit_message(embed=view.embed(), view=view)


class ConfirmDeleteView(OwnerView):
    def __init__(self, api: ShortUrlApi, owner_id: int, link: Link, *, back_to_panel: bool) -> None:
        super().__init__(api, owner_id)
        self.link = link
        self.back_to_panel = back_to_panel
        self.add_item(_button("Delete", discord.ButtonStyle.danger, self.on_confirm, row=0, emoji="🗑️"))
        self.add_item(_button("Cancel", discord.ButtonStyle.secondary, self.on_cancel, row=0))

    def embed(self) -> discord.Embed:
        embed = link_embed(self.api, self.link, "Delete this link?", COLOUR_DELETED)
        embed.set_footer(text="This cannot be undone.")
        return embed

    async def on_confirm(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        slug = str(self.link["slug"])
        await self.api.delete(slug)
        if self.back_to_panel:
            await show_panel(interaction, self)
            await interaction.followup.send(f"🗑️ `{slug}` deleted.", ephemeral=True)
            return
        self.stop()
        embed = discord.Embed(title="Link deleted", description=f"`{slug}` deleted successfully.", colour=COLOUR_DELETED)
        await interaction.edit_original_response(embed=embed, view=None)

    async def on_cancel(self, interaction: discord.Interaction) -> None:
        if self.back_to_panel:
            await interaction.response.defer()
            await show_panel(interaction, self, str(self.link["slug"]))
            return
        self.stop()
        await interaction.response.edit_message(content="Cancelled.", embed=None, view=None)


# ---------------------------------------------------------------- modals

class ShortenModal(ui.Modal, title="Shorten a link"):
    def __init__(self, panel: ShortPanelView) -> None:
        super().__init__(timeout=VIEW_TIMEOUT)
        self.panel = panel
        self.destination = ui.TextInput(placeholder="https://example.com/very/long/url", max_length=2048)
        self.slug = ui.TextInput(placeholder="Leave empty for a random slug", required=False, max_length=CUSTOM_SLUG_MAX)
        self.add_item(ui.Label(text="Destination URL", component=self.destination))
        self.add_item(ui.Label(text="Custom slug", description="Letters, digits, - and _", component=self.slug))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        link = await self.panel.api.create(self.destination.value, self.slug.value.strip() or None)
        await show_panel(interaction, self.panel, str(link["slug"]))
        await interaction.followup.send(
            embed=link_embed(self.panel.api, link, "✅ Link created", COLOUR_CREATED),
            view=ShareView(self.panel.api, self.panel.owner_id, link),
            ephemeral=True,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        if isinstance(error, ApiError):
            await error.send(interaction)
            return
        await super().on_error(interaction, error)


class UpdateModal(ui.Modal, title="Update link"):
    def __init__(self, panel: ShortPanelView, link: Link) -> None:
        super().__init__(timeout=VIEW_TIMEOUT)
        self.panel = panel
        self.link = link
        self.destination = ui.TextInput(default=str(link.get("destination_url") or ""), max_length=2048)
        self.slug = ui.TextInput(default=str(link.get("slug") or ""), max_length=NEW_SLUG_MAX)
        self.add_item(ui.Label(text="Destination URL", component=self.destination))
        self.add_item(ui.Label(text="Slug", description="Changing it keeps the old slug as a redirect (301).", component=self.slug))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        link, changed = await self.panel.api.edit(self.link, self.destination.value, self.slug.value)
        await show_panel(interaction, self.panel, str(link["slug"]))
        if changed:
            await interaction.followup.send(embed=link_embed(self.panel.api, link, "✏️ Link updated", COLOUR_UPDATED), ephemeral=True)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        if isinstance(error, ApiError):
            await error.send(interaction)
            return
        await super().on_error(interaction, error)


# ---------------------------------------------------------------- cog

class ShortUrlCommands(commands.Cog):
    def __init__(self, bot: BotApp):
        self.bot = bot

    def _api(self, interaction: discord.Interaction) -> ShortUrlApi:
        return ShortUrlApi(self.bot, interaction.user.id)

    async def _own_slugs(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            links = await self._api(interaction).cached_list(timeout=AUTOCOMPLETE_TIMEOUT)
        except ApiError:
            return []
        current = current.lower()
        return [
            app_commands.Choice(name=_truncate(f"{link['slug']} → {link.get('destination_url') or ''}", 100), value=str(link["slug"])[:100])
            for link in links
            if current in str(link["slug"]).lower() or current in str(link.get("destination_url") or "").lower()
        ][:25]

    async def _free_slugs(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        current = current.strip()
        choices: list[str] = [current] if current and len(current) <= CUSTOM_SLUG_MAX and SLUG_RE.match(current) else []
        try:
            choices += await self._api(interaction).suggest(prefix=current, count=10, timeout=AUTOCOMPLETE_TIMEOUT)
        except ApiError:
            pass
        unique = list(dict.fromkeys(choices))
        return [app_commands.Choice(name=slug, value=slug) for slug in unique[:25]]

    @app_commands.command(name="short", description="Open the URL shortener panel")
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def short(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        api = self._api(interaction)
        try:
            links, total = await api.list()
        except ApiError as e:
            await e.send(interaction)
            return
        view = ShortPanelView(api, interaction.user.id, links, total)
        view.message = await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True, wait=True)

    @app_commands.command(name="short_new", description="Shorten a new URL")
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(destination_url="Target (long) URL to shorten", slug="Optional custom slug. If empty, a random one is generated.")
    async def short_new(self, interaction: discord.Interaction, destination_url: str, slug: str | None = None) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        api = self._api(interaction)
        try:
            link = await api.create(destination_url, (slug or "").strip() or None)
        except ApiError as e:
            await e.send(interaction)
            return
        view = ShareView(api, interaction.user.id, link)
        view.message = await interaction.followup.send(embed=link_embed(api, link, "✅ Link created", COLOUR_CREATED), view=view, ephemeral=True, wait=True)

    short_new.autocomplete("slug")(_free_slugs)

    @app_commands.command(name="short_list", description="List all your shortened URLs")
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def short_list(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        api = self._api(interaction)
        try:
            links, total = await api.list()
        except ApiError as e:
            await e.send(interaction)
            return
        view = LinkListView(api, interaction.user.id, links, total, back_to_panel=False)
        view.message = await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True, wait=True)

    @app_commands.command(name="short_update", description="Change the destination and/or slug of one of your links")
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(slug="Link to update", destination_url="New destination URL", new_slug="New slug (the old one keeps redirecting)")
    async def short_update(self, interaction: discord.Interaction, slug: str, destination_url: str | None = None, new_slug: str | None = None) -> None:
        if not (destination_url or "").strip() and not (new_slug or "").strip():
            await interaction.response.send_message("Provide `destination_url` and/or `new_slug`.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        api = self._api(interaction)
        try:
            link = next((link for link in await api.cached_list() if link.get("slug") == slug), None)
            if link is None:
                raise ApiError(f"You have no link with slug `{slug}`.")
            link, _ = await api.edit(link, destination_url, new_slug)
        except ApiError as e:
            await e.send(interaction)
            return
        await interaction.followup.send(embed=link_embed(api, link, "✏️ Link updated", COLOUR_UPDATED), ephemeral=True)

    short_update.autocomplete("slug")(_own_slugs)

    @app_commands.command(name="short_delete", description="Delete one of your shortened URLs")
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(slug="Link to delete")
    async def short_delete(self, interaction: discord.Interaction, slug: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        api = self._api(interaction)
        try:
            link = next((link for link in await api.cached_list() if link.get("slug") == slug), None)
        except ApiError as e:
            await e.send(interaction)
            return
        if link is None:
            await interaction.followup.send(f"You have no link with slug `{slug}`.", ephemeral=True)
            return
        view = ConfirmDeleteView(api, interaction.user.id, link, back_to_panel=False)
        view.message = await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True, wait=True)

    short_delete.autocomplete("slug")(_own_slugs)


async def setup(bot: BotApp) -> None:
    await bot.add_cog(ShortUrlCommands(bot))
