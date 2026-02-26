# bot.py
import os
import re
import time
import sqlite3
import random
import asyncio
from datetime import timedelta
from collections import defaultdict, deque
from typing import Optional

import discord
from dotenv import load_dotenv

# ================== ENV ==================
load_dotenv()


def need_int(name: str) -> int:
    v = os.getenv(name, "").strip()
    if not v.isdigit():
        raise RuntimeError(f"{name} manquant ou invalide dans .env")
    return int(v)


def opt_int(name: str, default: int = 0) -> int:
    v = os.getenv(name, "").strip()
    if not v:
        return default
    if not v.isdigit():
        return default
    return int(v)


TOKEN = os.getenv("DISCORD_TOKEN")
if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN manquant dans .env")

PREFIX = "!"

STAFF_ROLE_ID = need_int("STAFF_ROLE_ID")
TICKET_CATEGORY_ID = need_int("TICKET_CATEGORY_ID")

LOG_CHANNEL_ID = need_int("LOG_CHANNEL_ID")
TICKET_LOG_CHANNEL_ID = need_int("TICKET_LOG_CHANNEL_ID")
ROLE_REQUEST_CHANNEL_ID = need_int("ROLE_REQUEST_CHANNEL_ID")

BLACKLIST_ROLE_ID = need_int("BLACKLIST_ROLE_ID")

# Auto roles (optionnels)
MEMBER_ROLE_ID = opt_int("MEMBER_ROLE_ID", 0)  # si 0 => cherche "membres"
VOICE_ROLE_ID = opt_int("VOICE_ROLE_ID", 0)  # si 0 => cherche "En vocal"

# ================== DM AUTO-REPLY (screens) ==================
SCREEN_1_PATH = "screen1.png"
SCREEN_2_PATH = "screen2.png"

# ================== DB (Blacklist + Warns + Whitelist + Giveaways) ==================
DB_PATH = "bot.db"
conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()

cur.execute(
    """
CREATE TABLE IF NOT EXISTS blacklist (
  user_id INTEGER PRIMARY KEY,
  reason TEXT,
  added_by INTEGER,
  added_at INTEGER
)
"""
)

cur.execute(
    """
CREATE TABLE IF NOT EXISTS warns (
  guild_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (guild_id, user_id)
)
"""
)

cur.execute(
    """
CREATE TABLE IF NOT EXISTS automod_whitelist (
  guild_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  added_by INTEGER,
  added_at INTEGER,
  PRIMARY KEY (guild_id, user_id)
)
"""
)

cur.execute(
    """
CREATE TABLE IF NOT EXISTS giveaways (
  guild_id INTEGER NOT NULL,
  channel_id INTEGER NOT NULL,
  message_id INTEGER PRIMARY KEY,
  host_id INTEGER NOT NULL,
  prize TEXT NOT NULL,
  end_at INTEGER NOT NULL,
  ended INTEGER NOT NULL DEFAULT 0
)
"""
)

conn.commit()


def db_blacklist_add(user_id: int, reason: str, added_by: int):
    cur.execute(
        "INSERT OR REPLACE INTO blacklist(user_id, reason, added_by, added_at) VALUES(?,?,?,?)",
        (user_id, reason, added_by, int(time.time())),
    )
    conn.commit()


def db_blacklist_remove(user_id: int):
    cur.execute("DELETE FROM blacklist WHERE user_id=?", (user_id,))
    conn.commit()


def db_blacklist_get(user_id: int) -> Optional[tuple]:
    cur.execute(
        "SELECT user_id, reason, added_by, added_at FROM blacklist WHERE user_id=?",
        (user_id,),
    )
    return cur.fetchone()


def db_warn_get(guild_id: int, user_id: int) -> int:
    cur.execute("SELECT count FROM warns WHERE guild_id=? AND user_id=?", (guild_id, user_id))
    row = cur.fetchone()
    return int(row[0]) if row else 0


def db_warn_set(guild_id: int, user_id: int, count: int):
    cur.execute(
        "INSERT OR REPLACE INTO warns(guild_id, user_id, count, updated_at) VALUES(?,?,?,?)",
        (guild_id, user_id, int(count), int(time.time())),
    )
    conn.commit()


def db_wl_add(guild_id: int, user_id: int, added_by: int):
    cur.execute(
        "INSERT OR REPLACE INTO automod_whitelist(guild_id, user_id, added_by, added_at) VALUES(?,?,?,?)",
        (guild_id, user_id, added_by, int(time.time())),
    )
    conn.commit()


def db_wl_remove(guild_id: int, user_id: int):
    cur.execute("DELETE FROM automod_whitelist WHERE guild_id=? AND user_id=?", (guild_id, user_id))
    conn.commit()


def db_wl_has(guild_id: int, user_id: int) -> bool:
    cur.execute("SELECT 1 FROM automod_whitelist WHERE guild_id=? AND user_id=?", (guild_id, user_id))
    return cur.fetchone() is not None


def db_gw_add(guild_id: int, channel_id: int, message_id: int, host_id: int, prize: str, end_at: int):
    cur.execute(
        "INSERT OR REPLACE INTO giveaways(guild_id, channel_id, message_id, host_id, prize, end_at, ended) VALUES(?,?,?,?,?,?,0)",
        (guild_id, channel_id, message_id, host_id, prize, end_at),
    )
    conn.commit()


def db_gw_mark_ended(message_id: int):
    cur.execute("UPDATE giveaways SET ended=1 WHERE message_id=?", (message_id,))
    conn.commit()


def db_gw_get(message_id: int) -> Optional[tuple]:
    cur.execute(
        "SELECT guild_id, channel_id, message_id, host_id, prize, end_at, ended FROM giveaways WHERE message_id=?",
        (message_id,),
    )
    return cur.fetchone()


def db_gw_list_pending(limit: int = 50) -> list[tuple]:
    now = int(time.time())
    cur.execute(
        "SELECT guild_id, channel_id, message_id, host_id, prize, end_at FROM giveaways WHERE ended=0 AND end_at<=? LIMIT ?",
        (now, limit),
    )
    return cur.fetchall()


# ================== CLIENT ==================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True
intents.voice_states = True
client = discord.Client(intents=intents)

# ================== STYLE EMBEDS ==================
C_NEON_GREEN = discord.Color.from_rgb(0, 235, 160)
C_NEON_BLUE = discord.Color.from_rgb(80, 170, 255)
C_NEON_ORANGE = discord.Color.from_rgb(255, 175, 75)
C_NEON_RED = discord.Color.from_rgb(255, 70, 90)


def fx_embed(guild: discord.Guild, title: str, icon: str, color: discord.Color) -> discord.Embed:
    e = discord.Embed(title=f"{icon} {title}", color=color)
    e.timestamp = discord.utils.utcnow()
    if guild.icon:
        e.set_thumbnail(url=guild.icon.url)
    e.set_footer(text=f"{guild.name} • Logs")
    return e


def get_text_channel(guild: discord.Guild, channel_id: int) -> Optional[discord.TextChannel]:
    ch = guild.get_channel(channel_id)
    return ch if isinstance(ch, discord.TextChannel) else None


def is_staff(member: discord.Member) -> bool:
    return any(r.id == STAFF_ROLE_ID for r in member.roles)


def is_ticket_channel(ch: discord.abc.GuildChannel) -> bool:
    return isinstance(ch, discord.TextChannel) and ch.name.startswith("ticket-")


def get_ticket_category(guild: discord.Guild) -> Optional[discord.CategoryChannel]:
    cat = guild.get_channel(TICKET_CATEGORY_ID)
    return cat if isinstance(cat, discord.CategoryChannel) else None


def clean_channel_name(name: str) -> str:
    name = name.lower()
    name = re.sub(r"[^a-z0-9\-]", "-", name)
    name = re.sub(r"-{2,}", "-", name).strip("-")
    return name[:90] if name else "ticket"


def get_or_find_role(guild: discord.Guild, role_id: int, fallback_name: str) -> Optional[discord.Role]:
    if role_id and role_id != 0:
        r = guild.get_role(role_id)
        if r:
            return r
    return discord.utils.get(guild.roles, name=fallback_name)


async def send_log(guild: discord.Guild, embed: discord.Embed):
    ch = get_text_channel(guild, LOG_CHANNEL_ID)
    if not ch:
        print("[LOG] Channel introuvable:", LOG_CHANNEL_ID)
        return
    try:
        await ch.send(embed=embed)
    except Exception as e:
        print("[LOG] erreur:", e)


async def send_ticket_log(guild: discord.Guild, embed: discord.Embed):
    ch = get_text_channel(guild, TICKET_LOG_CHANNEL_ID)
    if not ch:
        print("[TICKET LOG] Channel introuvable:", TICKET_LOG_CHANNEL_ID)
        return
    try:
        await ch.send(embed=embed)
    except Exception as e:
        print("[TICKET LOG] erreur:", e)


# ================== AUTO-MOD ==================
URL_REGEX = re.compile(r"(https?://\S+|discord\.gg/\S+)", re.IGNORECASE)

AUTOMOD_TIMEOUT_1 = 10 * 60
AUTOMOD_TIMEOUT_2 = 60 * 60
AUTOMOD_TIMEOUT_3 = 24 * 60 * 60

SPAM_MAX_MSG = 6
SPAM_WINDOW_SEC = 6

CAPS_MIN_LEN = 10
CAPS_RATIO = 0.85

MENTION_SPAM_MAX = 6
LINKS_MAX_PER_MSG = 1

BAD_PHRASES = [
    "nique ta mere",
    "nique ta mère",
    "ntm",
    "fdp",
    "fils de pute",
    "sale pute",
    "enculé",
    "encule",
    "pute",
    "salope",
]


def build_bad_regex(phrases: list[str]) -> re.Pattern:
    escaped = []
    for p in phrases:
        p = p.lower().strip()
        p = re.escape(p)
        p = p.replace(r"\ ", r"[\s\W_]+")
        escaped.append(p)
    return re.compile(r"(" + "|".join(escaped) + r")", re.IGNORECASE)


BAD_RE = build_bad_regex(BAD_PHRASES)

violations: dict[tuple[int, int], int] = defaultdict(int)
msg_times: dict[tuple[int, int], deque] = defaultdict(deque)


async def timeout_member(member: discord.Member, seconds: int, reason: str) -> bool:
    try:
        until = discord.utils.utcnow() + timedelta(seconds=seconds)
        await member.edit(timed_out_until=until, reason=reason)
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False


def next_timeout_seconds(guild_id: int, user_id: int) -> int:
    key = (guild_id, user_id)
    violations[key] += 1
    v = violations[key]
    if v == 1:
        return AUTOMOD_TIMEOUT_1
    if v == 2:
        return AUTOMOD_TIMEOUT_2
    return AUTOMOD_TIMEOUT_3


async def automod_check(message: discord.Message) -> bool:
    if message.author.bot or not message.guild:
        return False
    if message.content.startswith(PREFIX):
        return False
    if not isinstance(message.author, discord.Member):
        return False

    # Staff bypass + WL bypass
    if is_staff(message.author):
        return False
    if db_wl_has(message.guild.id, message.author.id):
        return False

    guild = message.guild
    member = message.author
    content = message.content
    now = time.time()
    key = (guild.id, member.id)

    # Vulgarité
    if BAD_RE.search(content):
        try:
            await message.delete()
        except discord.Forbidden:
            pass
        sec = next_timeout_seconds(guild.id, member.id)
        did = await timeout_member(member, sec, "AutoMod: vulgarité/insulte")
        e = fx_embed(guild, "AutoMod — Vulgarité", "🧼", C_NEON_RED)
        e.add_field(name="User", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Channel", value=message.channel.mention, inline=True)
        e.add_field(name="Sanction", value=f"{'Timeout' if did else 'Delete only'} `{sec}s`", inline=False)
        await send_log(guild, e)
        return True

    # Flood
    dq = msg_times[key]
    dq.append(now)
    while dq and now - dq[0] > SPAM_WINDOW_SEC:
        dq.popleft()
    if len(dq) >= SPAM_MAX_MSG:
        try:
            await message.delete()
        except discord.Forbidden:
            pass
        sec = next_timeout_seconds(guild.id, member.id)
        did = await timeout_member(member, sec, "AutoMod: spam messages")
        e = fx_embed(guild, "AutoMod — Spam messages", "🛡️", C_NEON_ORANGE)
        e.add_field(name="User", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Channel", value=message.channel.mention, inline=True)
        e.add_field(name="Sanction", value=f"{'Timeout' if did else 'Delete only'} `{sec}s`", inline=False)
        await send_log(guild, e)
        return True

    # Full caps
    if len(content) >= CAPS_MIN_LEN:
        letters = [c for c in content if c.isalpha()]
        if len(letters) >= 6:
            upper = sum(1 for c in letters if c.isupper())
            if (upper / len(letters)) >= CAPS_RATIO:
                try:
                    await message.delete()
                except discord.Forbidden:
                    return False
                sec = next_timeout_seconds(guild.id, member.id)
                did = await timeout_member(member, sec, "AutoMod: full caps")
                e = fx_embed(guild, "AutoMod — Full Caps", "🛡️", C_NEON_ORANGE)
                e.add_field(name="User", value=f"{member.mention}\n`{member.id}`", inline=True)
                e.add_field(name="Channel", value=message.channel.mention, inline=True)
                e.add_field(name="Sanction", value=f"{'Timeout' if did else 'Delete only'} `{sec}s`", inline=False)
                await send_log(guild, e)
                return True

    # Mention spam
    if len(message.mentions) >= MENTION_SPAM_MAX:
        try:
            await message.delete()
        except discord.Forbidden:
            pass
        sec = next_timeout_seconds(guild.id, member.id)
        did = await timeout_member(member, sec, "AutoMod: mention spam")
        e = fx_embed(guild, "AutoMod — Mention Spam", "🛡️", C_NEON_ORANGE)
        e.add_field(name="User", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Mentions", value=f"`{len(message.mentions)}`", inline=True)
        e.add_field(name="Sanction", value=f"{'Timeout' if did else 'Delete only'} `{sec}s`", inline=False)
        await send_log(guild, e)
        return True

    # Multi-links
    links = URL_REGEX.findall(content)
    if links and len(links) > LINKS_MAX_PER_MSG:
        try:
            await message.delete()
        except discord.Forbidden:
            pass
        sec = next_timeout_seconds(guild.id, member.id)
        did = await timeout_member(member, sec, "AutoMod: multi links")
        e = fx_embed(guild, "AutoMod — Multi Links", "🛡️", C_NEON_ORANGE)
        e.add_field(name="User", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Links", value=f"`{len(links)}`", inline=True)
        e.add_field(name="Sanction", value=f"{'Timeout' if did else 'Delete only'} `{sec}s`", inline=False)
        await send_log(guild, e)
        return True

    return False


# ================== WARN SYSTEM (3 warns -> 24h timeout) ==================
WARNS_BEFORE_TO = 3
WARN_TO_SECONDS = 24 * 60 * 60


async def warn_add(guild: discord.Guild, target: discord.Member, by: discord.Member, reason: str) -> int:
    c = db_warn_get(guild.id, target.id) + 1
    db_warn_set(guild.id, target.id, c)

    e = fx_embed(guild, "Warn", "⚠️", C_NEON_ORANGE)
    e.add_field(name="Target", value=f"{target.mention}\n`{target.id}`", inline=True)
    e.add_field(name="By", value=f"{by.mention}\n`{by.id}`", inline=True)
    e.add_field(name="Count", value=f"`{c}/{WARNS_BEFORE_TO}`", inline=True)
    e.add_field(name="Reason", value=reason, inline=False)
    await send_log(guild, e)

    if c >= WARNS_BEFORE_TO:
        ok = await timeout_member(target, WARN_TO_SECONDS, f"3 warns → TO 24h | {reason}")
        db_warn_set(guild.id, target.id, 0)
        return 3 if ok else 999
    return c


# ================== JOIN/LEAVE + AUTO ROLE ==================
@client.event
async def on_member_join(member: discord.Member):
    row = db_blacklist_get(member.id)
    if row:
        role = member.guild.get_role(BLACKLIST_ROLE_ID)
        if role:
            try:
                await member.add_roles(role, reason="Blacklist persistante (DB)")
            except discord.Forbidden:
                pass

    auto_role = get_or_find_role(member.guild, MEMBER_ROLE_ID, "membres")
    if auto_role:
        try:
            await member.add_roles(auto_role, reason="Auto-role join")
        except discord.Forbidden:
            pass

    e = fx_embed(member.guild, "Member Joined", "🟢", C_NEON_GREEN)
    e.add_field(name="User", value=f"{member.mention}\n`{member.id}`", inline=True)
    e.add_field(name="Account created", value=member.created_at.strftime("`%Y-%m-%d %H:%M UTC`"), inline=True)
    await send_log(member.guild, e)


@client.event
async def on_member_remove(member: discord.Member):
    e = fx_embed(member.guild, "Member Left", "🔴", C_NEON_RED)
    e.add_field(name="User", value=f"{member}\n`{member.id}`", inline=True)
    await send_log(member.guild, e)


# ================== VOICE ROLE AUTO ADD/REMOVE ==================
@client.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    voice_role = get_or_find_role(member.guild, VOICE_ROLE_ID, "En vocal")
    if not voice_role:
        return

    if before.channel is None and after.channel is not None:
        try:
            await member.add_roles(voice_role, reason="Auto voice role (join)")
        except discord.Forbidden:
            pass

    if before.channel is not None and after.channel is None:
        try:
            await member.remove_roles(voice_role, reason="Auto voice role (leave)")
        except discord.Forbidden:
            pass


# ================== ROLE REQUEST (buttons) ==================
def is_dangerous_role(role: discord.Role) -> bool:
    perms = role.permissions
    return perms.administrator or perms.manage_guild or perms.manage_roles or perms.ban_members or perms.kick_members


class RoleRequestButtons(discord.ui.View):
    def __init__(self, requester_id: int, role_id: int):
        super().__init__(timeout=None)
        self.requester_id = requester_id
        self.role_id = role_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff uniquement.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Accepter", style=discord.ButtonStyle.success, emoji="✅")
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)

        guild = interaction.guild
        requester = guild.get_member(self.requester_id) if guild else None
        role = guild.get_role(self.role_id) if guild else None
        if not guild or not requester or not role:
            return await interaction.followup.send("❌ Utilisateur ou rôle introuvable.", ephemeral=True)

        me = guild.me
        if me is None or me.top_role <= role:
            return await interaction.followup.send("❌ Rôle trop haut (hiérarchie).", ephemeral=True)

        try:
            await requester.add_roles(role, reason=f"Role request accepted by {interaction.user}")
        except discord.Forbidden:
            return await interaction.followup.send("❌ Permission Manage Roles manquante.", ephemeral=True)

        e = fx_embed(guild, "Demande de rôle — Acceptée", "✅", C_NEON_GREEN)
        e.add_field(name="Utilisateur", value=f"{requester.mention}\n`{requester.id}`", inline=True)
        e.add_field(name="Rôle", value=f"{role.mention}\n`{role.id}`", inline=True)
        e.add_field(name="Staff", value=f"{interaction.user.mention}\n`{interaction.user.id}`", inline=True)
        await send_log(guild, e)

        try:
            msg = interaction.message
            if msg and msg.embeds:
                old = msg.embeds[0]
                new = discord.Embed.from_dict(old.to_dict())
                new.color = C_NEON_GREEN
                new.add_field(name="✅ Décision", value=f"Accepté par {interaction.user.mention}", inline=False)
                self.disable_all_items()
                await msg.edit(embed=new, view=self)
        except Exception:
            pass

        await interaction.followup.send("✅ Rôle attribué.", ephemeral=True)

    @discord.ui.button(label="Refuser", style=discord.ButtonStyle.danger, emoji="❌")
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            return await interaction.followup.send("❌ Guild introuvable.", ephemeral=True)

        e = fx_embed(guild, "Demande de rôle — Refusée", "❌", C_NEON_RED)
        e.add_field(name="Staff", value=f"{interaction.user.mention}\n`{interaction.user.id}`", inline=False)
        await send_log(guild, e)

        try:
            msg = interaction.message
            if msg and msg.embeds:
                old = msg.embeds[0]
                new = discord.Embed.from_dict(old.to_dict())
                new.color = C_NEON_RED
                new.add_field(name="❌ Décision", value=f"Refusé par {interaction.user.mention}", inline=False)
                self.disable_all_items()
                await msg.edit(embed=new, view=self)
        except Exception:
            pass

        await interaction.followup.send("❌ Demande refusée.", ephemeral=True)


# ================== TICKETS ==================
class TicketControls(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not is_ticket_channel(interaction.channel):
            await interaction.response.send_message("❌ Pas dans un ticket.", ephemeral=True)
            return False
        if not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff uniquement.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Claim", style=discord.ButtonStyle.primary, emoji="🧾")
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        ch: discord.TextChannel = interaction.channel  # type: ignore
        await ch.send(f"🧾 Ticket pris en charge par {interaction.user.mention}")

        e = fx_embed(interaction.guild, "Ticket — Claim", "🎫", C_NEON_BLUE)  # type: ignore
        e.add_field(name="Staff", value=f"{interaction.user.mention}\n`{interaction.user.id}`", inline=True)
        e.add_field(name="Channel", value=ch.mention, inline=True)
        await send_ticket_log(interaction.guild, e)  # type: ignore

        await interaction.response.send_message("✅ Claim.", ephemeral=True)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        ch: discord.TextChannel = interaction.channel  # type: ignore

        e = fx_embed(interaction.guild, "Ticket — Closed", "🎫", C_NEON_RED)  # type: ignore
        e.add_field(name="Staff", value=f"{interaction.user.mention}\n`{interaction.user.id}`", inline=True)
        e.add_field(name="Channel", value=f"<#{ch.id}>", inline=True)
        await send_ticket_log(interaction.guild, e)  # type: ignore

        await ch.delete(reason=f"Ticket closed by {interaction.user}")
        await interaction.response.send_message("✅ Closed.", ephemeral=True)


class TicketSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label="Contact staff", emoji="📩", description="Contacter le staff"),
            discord.SelectOption(label="Recrutement staff", emoji="🧑‍💼", description="Candidature / recrutement"),
            discord.SelectOption(label="Questions", emoji="❓", description="Poser une question"),
            discord.SelectOption(label="Autres", emoji="🧩", description="Autre demande"),
        ]
        super().__init__(placeholder="Fais un choix", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("❌ Impossible ici.", ephemeral=True)

        category = get_ticket_category(interaction.guild)
        if not category:
            return await interaction.response.send_message(
                "❌ Catégorie ticket introuvable (TICKET_CATEGORY_ID).", ephemeral=True
            )

        existing = discord.utils.get(category.text_channels, name=f"ticket-{interaction.user.id}")
        if existing:
            return await interaction.response.send_message(f"❌ Tu as déjà un ticket : {existing.mention}", ephemeral=True)

        staff_role = interaction.guild.get_role(STAFF_ROLE_ID)
        overwrites = {
            interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            interaction.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        if staff_role:
            overwrites[staff_role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )

        ticket_type = self.values[0]
        ch = await interaction.guild.create_text_channel(
            name=f"ticket-{interaction.user.id}",
            category=category,
            overwrites=overwrites,
            topic=f"Ticket user={interaction.user} ({interaction.user.id}) | type={ticket_type}",
        )

        embed = discord.Embed(
            title="🎫 Ticket",
            description=(
                f"**Utilisateur :** {interaction.user.mention}\n"
                f"**Catégorie :** `{ticket_type}`\n\n"
                "Explique ta demande ci-dessous."
            ),
            color=C_NEON_GREEN,
        )
        await ch.send(embed=embed, view=TicketControls())
        await interaction.response.send_message(f"✅ Ticket créé : {ch.mention}", ephemeral=True)

        lg = fx_embed(interaction.guild, "Ticket — Created", "🎫", C_NEON_GREEN)
        lg.add_field(name="User", value=f"{interaction.user.mention}\n`{interaction.user.id}`", inline=True)
        lg.add_field(name="Category", value=f"`{ticket_type}`", inline=True)
        lg.add_field(name="Channel", value=ch.mention, inline=True)
        await send_ticket_log(interaction.guild, lg)


class TicketPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketSelect())


# ================== MANAGE MEMBRES PANEL (SANS ROLES) ==================
class MpModal(discord.ui.Modal, title="📨 Envoyer un MP"):
    content = discord.ui.TextInput(label="Message", style=discord.TextStyle.paragraph, max_length=1800, required=True)

    def __init__(self, target_id: int):
        super().__init__()
        self.target_id = target_id

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if not guild:
            return await interaction.followup.send("❌ Guild introuvable.", ephemeral=True)
        target = guild.get_member(self.target_id)
        if not target:
            return await interaction.followup.send("❌ Membre introuvable.", ephemeral=True)
        try:
            await target.send(str(self.content))
            await interaction.followup.send("✅ MP envoyé.", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("❌ Impossible (DM fermés).", ephemeral=True)


class ManageMemberView(discord.ui.View):
    def __init__(self, target_id: int):
        super().__init__(timeout=180)
        self.target_id = target_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff uniquement.", ephemeral=True)
            return False
        return True

    async def _get_target(self, interaction: discord.Interaction) -> Optional[discord.Member]:
        return interaction.guild.get_member(self.target_id) if interaction.guild else None

    @discord.ui.button(label="MP", style=discord.ButtonStyle.secondary, emoji="📨")
    async def btn_mp(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MpModal(self.target_id))

    @discord.ui.button(label="Warn", style=discord.ButtonStyle.secondary, emoji="⚠️")
    async def btn_warn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        target = await self._get_target(interaction)
        if not target:
            return await interaction.followup.send("❌ Membre introuvable.", ephemeral=True)
        c = await warn_add(interaction.guild, target, interaction.user, "Warn via panel")  # type: ignore
        if c == 3:
            await interaction.followup.send("✅ Warn ajouté. **3 warns => TO 24h appliqué**.", ephemeral=True)
        elif c == 999:
            await interaction.followup.send("⚠️ Warn ajouté, mais **timeout impossible**.", ephemeral=True)
        else:
            await interaction.followup.send(f"✅ Warn ajouté. (`{c}/3`)", ephemeral=True)

    @discord.ui.button(label="Timeout 10m", style=discord.ButtonStyle.primary, emoji="🔇")
    async def btn_to(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        target = await self._get_target(interaction)
        if not target:
            return await interaction.followup.send("❌ Membre introuvable.", ephemeral=True)
        ok = await timeout_member(target, 10 * 60, "Timeout via panel")
        await interaction.followup.send("✅ Timeout 10m appliqué." if ok else "❌ Timeout impossible.", ephemeral=True)

    @discord.ui.button(label="Untimeout", style=discord.ButtonStyle.primary, emoji="🔊")
    async def btn_unto(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        target = await self._get_target(interaction)
        if not target:
            return await interaction.followup.send("❌ Membre introuvable.", ephemeral=True)
        try:
            await target.edit(timed_out_until=None, reason="Untimeout via panel")
            await interaction.followup.send("✅ Untimeout OK.", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("❌ Untimeout impossible.", ephemeral=True)

    @discord.ui.button(label="Kick", style=discord.ButtonStyle.danger, emoji="👢")
    async def btn_kick(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        target = await self._get_target(interaction)
        if not target:
            return await interaction.followup.send("❌ Membre introuvable.", ephemeral=True)
        try:
            await target.kick(reason=f"Kick via panel by {interaction.user}")
            await interaction.followup.send("✅ Kick OK.", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("❌ Kick impossible.", ephemeral=True)

    @discord.ui.button(label="Ban", style=discord.ButtonStyle.danger, emoji="🔨")
    async def btn_ban(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        target = await self._get_target(interaction)
        if not target:
            return await interaction.followup.send("❌ Membre introuvable.", ephemeral=True)
        try:
            await target.ban(reason=f"Ban via panel by {interaction.user}", delete_message_days=0)
            await interaction.followup.send("✅ Ban OK.", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("❌ Ban impossible.", ephemeral=True)


# ================== GIVEAWAYS ==================
def parse_duration_to_seconds(s: str) -> int:
    s = s.strip().lower()
    m = re.match(r"^(\d+)(s|m|h|d)$", s)
    if not m:
        raise ValueError("durée invalide")
    n = int(m.group(1))
    unit = m.group(2)
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return n * mult


async def giveaway_pick_winner(msg: discord.Message) -> Optional[discord.User]:
    for reaction in msg.reactions:
        if str(reaction.emoji) == "🎉":
            users = [u async for u in reaction.users() if not u.bot]
            if not users:
                return None
            return random.choice(users)
    return None


async def giveaway_end(guild_id: int, channel_id: int, message_id: int):
    row = db_gw_get(message_id)
    if not row:
        return
    if int(row[6]) == 1:
        return

    guild = client.get_guild(guild_id)
    if not guild:
        return
    ch = guild.get_channel(channel_id)
    if not isinstance(ch, discord.TextChannel):
        return

    try:
        msg = await ch.fetch_message(message_id)
    except Exception:
        db_gw_mark_ended(message_id)
        return

    winner = await giveaway_pick_winner(msg)
    db_gw_mark_ended(message_id)

    try:
        e = (
            discord.Embed.from_dict(msg.embeds[0].to_dict())
            if msg.embeds
            else discord.Embed(title="🎉 GIVEAWAY", color=C_NEON_BLUE)
        )
        e.color = C_NEON_GREEN
        e.add_field(name="🏆 Gagnant", value=(winner.mention if winner else "Personne"), inline=False)
        await msg.edit(embed=e, view=None)
    except Exception:
        pass

    if winner:
        await ch.send(f"🎉 Bravo {winner.mention} ! Tu as gagné **{row[4]}**.")
    else:
        await ch.send("🎉 Giveaway terminé — aucun participant.")


async def giveaways_tick_loop():
    await client.wait_until_ready()
    while not client.is_closed():
        try:
            due = db_gw_list_pending(limit=20)
            for (gid, cid, mid, host_id, prize, end_at) in due:
                await giveaway_end(int(gid), int(cid), int(mid))
        except Exception as e:
            print("[GIVEAWAYS] erreur loop:", e)
        await discord.utils.sleep_until(discord.utils.utcnow() + timedelta(seconds=15))


# ================== UTILS ==================
async def delete_invocation(message: discord.Message):
    try:
        await message.delete()
    except discord.Forbidden:
        pass


# Track last !an message per ticket channel for !edit
last_an_message: dict[int, int] = {}  # channel_id -> message_id

# ================== EVENTS ==================
@client.event
async def on_ready():
    print(f"✅ Connecté en tant que {client.user} (id: {client.user.id})")
    asyncio.create_task(giveaways_tick_loop())


@client.event
async def on_message(message: discord.Message):
    # ✅ AUTO-REPLY DM
    if message.guild is None and not message.author.bot:
        try:
            files = [discord.File(SCREEN_1_PATH), discord.File(SCREEN_2_PATH)]
            await message.channel.send(files=files)
        except Exception as e:
            print("[DM AUTO-REPLY] erreur:", e)
        return

    # AutoMod
    if await automod_check(message):
        return

    if message.author.bot or not message.guild:
        return
    if not message.content.startswith(PREFIX):
        return

    guild = message.guild
    member = message.author if isinstance(message.author, discord.Member) else None

    raw = message.content[len(PREFIX) :].strip()
    parts = raw.split()
    if not parts:
        return
    cmd = parts[0].lower()
    args = parts[1:]

    # ================== HELP ==================
    if cmd == "help":
        e = discord.Embed(title="📌 Aide du bot", color=C_NEON_GREEN)
        e.description = "Commandes principales + modération + tickets + giveaways."

        e.add_field(
            name="🎫 Tickets",
            value=(
                "`!embedticket` (staff) → envoie le panel tickets\n"
                "Dans un ticket (staff) : `!rename <nom>` • `!move <catégorie>` • `!lock` • `!unlock` • `!close`\n"
                "`!an <message>` → message anonyme\n"
                "`!edit <nouveau message>` → édite le dernier message `!an` du ticket"
            ),
            inline=False,
        )

        e.add_field(
            name="🛡️ Modération (staff)",
            value=(
                "`!clear <1-100>`\n"
                "`!ban @membre [raison]` • `!unban <id>`\n"
                "`!kick @membre [raison]`\n"
                "`!mute @membre <minutes> [raison]` • `!unmute @membre`\n"
                "`!mp @membre <message...>`\n"
                "`!move @membre #vocal` • `!moveall @membre`\n"
                "`!warn @membre [raison]` (3 warns => TO 24h)\n"
                "`!wl @membre` / `!unwl @membre` (bypass automod)\n"
                "`!lock [#salon]` / `!unlock [#salon]`\n"
                "`!role @membre @Role [raison]`\n"
                "`!bl @membre [raison]` • `!unbl @membre`\n"
                "`!managemembres @membre` (panel: MP + sanctions)"
            ),
            inline=False,
        )

        e.add_field(name="🎉 Giveaways", value="`!gstart 10m Nitro` • `!gend <message_id>` • `!greroll <message_id>`", inline=False)
        e.add_field(name="✨ Fun", value="`!coinflip` • `!8ball <question>` • `!joke`", inline=False)
        e.add_field(name="🧩 Utilitaires", value="`!embed #salon | titre | description | #RRGGBB`", inline=False)

        await message.channel.send(embed=e)
        return

    # ================== FUN ==================
    if cmd == "coinflip":
        await message.channel.send(f"🪙 **{random.choice(['Pile', 'Face'])}**")
        return

    if cmd == "8ball":
        if not args:
            await message.reply("✅ Utilisation : `!8ball <question>`")
            return
        q = " ".join(args)
        answers = ["Oui.", "Non.", "Peut-être.", "Clairement.", "J'en doute.", "Plus tard.", "Certain.", "Impossible.", "Ça sent bon.", "Bof…"]
        e = discord.Embed(title="🎱 8Ball", color=C_NEON_BLUE)
        e.add_field(name="Question", value=q, inline=False)
        e.add_field(name="Réponse", value=random.choice(answers), inline=False)
        await message.channel.send(embed=e)
        return

    if cmd == "joke":
        jokes = [
            "Pourquoi les plongeurs plongent-ils toujours en arrière ? Parce que sinon ils tombent dans le bateau.",
            "Pourquoi les programmeurs confondent Halloween et Noël ? Parce que OCT 31 = DEC 25.",
            "J’ai essayé d’écrire une blague sur les UDP… mais je ne suis pas sûr que tu la reçoives.",
        ]
        await message.channel.send(f"😂 {random.choice(jokes)}")
        return

    # ================== EMBED BUILDER (staff) ==================
    if cmd == "embed":
        if not member or not is_staff(member):
            await message.reply("❌ Staff uniquement.")
            return
        try:
            payload = raw[len("embed") :].strip()
            parts2 = [p.strip() for p in payload.split("|")]
            if len(parts2) < 3:
                raise ValueError

            ch = message.channel_mentions[0] if message.channel_mentions else message.channel
            title = parts2[1]
            desc = parts2[2]
            col = C_NEON_BLUE
            if len(parts2) >= 4:
                hx = parts2[3].lstrip("#")
                if len(hx) == 6:
                    col = discord.Color(int(hx, 16))

            e = discord.Embed(title=title, description=desc, color=col)
            e.set_footer(text=f"Envoyé par {member}", icon_url=member.display_avatar.url)
            await ch.send(embed=e)
            await message.reply("✅ Embed envoyé.")
        except Exception:
            await message.reply("❌ Format:\n`!embed #salon | titre | description | #RRGGBB`")
        return

    # ================== TICKET PANEL (staff) ==================
    if cmd == "embedticket":
        if not member or not is_staff(member):
            await message.reply("❌ Staff uniquement.")
            return
        panel = discord.Embed(title="🎫 Tickets", description="Choisis une catégorie ci-dessous pour ouvrir un ticket.", color=C_NEON_GREEN)
        await message.channel.send(embed=panel, view=TicketPanel())
        return

    # ================== DEMANDE DE ROLE ==================
    if cmd in ("demanderole", "demandrole"):
        if not member:
            return
        if not message.role_mentions:
            await message.reply("✅ Utilisation : `!demanderole @Role [raison]`")
            return

        role = message.role_mentions[0]
        if is_dangerous_role(role):
            await message.reply("❌ Tu ne peux pas demander ce rôle.")
            return

        req_ch = get_text_channel(guild, ROLE_REQUEST_CHANNEL_ID)
        if not req_ch:
            await message.reply("❌ Salon demandes introuvable (ROLE_REQUEST_CHANNEL_ID).")
            return

        reason = " ".join(args[1:]) if len(args) > 1 else "Aucune raison fournie"

        embed = fx_embed(guild, "Demande de rôle", "📌", C_NEON_BLUE)
        embed.add_field(name="Utilisateur", value=f"{message.author.mention}\n`{message.author.id}`", inline=True)
        embed.add_field(name="Rôle demandé", value=f"{role.mention}\n`{role.id}`", inline=True)
        embed.add_field(name="Raison", value=reason, inline=False)

        await req_ch.send(embed=embed, view=RoleRequestButtons(message.author.id, role.id))
        await message.reply("✅ Ta demande a été envoyée au staff.")
        return

    # ================== INTERNAL TICKET COMMANDS (staff only) ==================
    if isinstance(message.channel, discord.TextChannel) and is_ticket_channel(message.channel):
        if not member or not is_staff(member):
            return

        await delete_invocation(message)

        if cmd == "rename" and args:
            new_name = clean_channel_name("-".join(args))
            await message.channel.edit(name=new_name, reason=f"Ticket rename by {member}")
            lg = fx_embed(guild, "Ticket — Rename", "🎫", C_NEON_BLUE)
            lg.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
            lg.add_field(name="New name", value=f"`{new_name}`", inline=True)
            lg.add_field(name="Channel", value=f"<#{message.channel.id}>", inline=True)
            await send_ticket_log(guild, lg)
            return

        if cmd == "close":
            lg = fx_embed(guild, "Ticket — Closed (cmd)", "🎫", C_NEON_RED)
            lg.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
            lg.add_field(name="Channel", value=f"<#{message.channel.id}>", inline=True)
            await send_ticket_log(guild, lg)
            await message.channel.delete(reason=f"Ticket closed by {member}")
            return

        if cmd in ("lock", "unlock"):
            ow = message.channel.overwrites_for(guild.default_role)
            ow.send_messages = (False if cmd == "lock" else None)
            await message.channel.set_permissions(guild.default_role, overwrite=ow, reason=f"{cmd} by {member}")
            lg = fx_embed(guild, f"Ticket — {cmd.title()}", "🎫", C_NEON_ORANGE if cmd == "lock" else C_NEON_BLUE)
            lg.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
            lg.add_field(name="Channel", value=message.channel.mention, inline=True)
            await send_ticket_log(guild, lg)
            return

        if cmd == "an" and args:
            text = " ".join(args)
            sent = await message.channel.send(f"🕵️ **Staff :** {text}")
            last_an_message[message.channel.id] = sent.id

            lg = fx_embed(guild, "Ticket — Anonymous reply", "🎫", C_NEON_BLUE)
            lg.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
            lg.add_field(name="Channel", value=message.channel.mention, inline=True)
            await send_ticket_log(guild, lg)
            return

        if cmd == "edit" and args:
            if message.channel.id not in last_an_message:
                await message.channel.send("❌ Aucun message `!an` à modifier dans ce ticket.")
                return
            msg_id = last_an_message[message.channel.id]
            try:
                msg_to_edit = await message.channel.fetch_message(msg_id)
            except discord.NotFound:
                await message.channel.send("❌ Le message à modifier est introuvable.")
                return
            except discord.Forbidden:
                await message.channel.send("❌ Je n'ai pas accès à ce message.")
                return

            new_text = " ".join(args)
            try:
                await msg_to_edit.edit(content=f"🕵️ **Staff :** {new_text}")
            except discord.Forbidden:
                await message.channel.send("❌ Impossible de modifier (permissions).")
                return

            lg = fx_embed(guild, "Ticket — Anonymous edit", "✏️", C_NEON_ORANGE)
            lg.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
            lg.add_field(name="Channel", value=message.channel.mention, inline=True)
            await send_ticket_log(guild, lg)
            return

        if cmd == "move" and args:
            target_name = " ".join(args).lower()
            target_cat = next((c for c in guild.categories if c.name.lower() == target_name), None)
            if target_cat:
                await message.channel.edit(category=target_cat, reason=f"Ticket move by {member}")
                lg = fx_embed(guild, "Ticket — Move", "🎫", C_NEON_BLUE)
                lg.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
                lg.add_field(name="To", value=f"`{target_cat.name}`", inline=True)
                lg.add_field(name="Channel", value=f"<#{message.channel.id}>", inline=True)
                await send_ticket_log(guild, lg)
            return

        return  # stop: dans un ticket on n'exécute pas les autres commandes

    # ================== STAFF MOD COMMANDS ==================
    staff_cmds = {
        "clear",
        "purge",
        "ban",
        "unban",
        "kick",
        "mute",
        "timeout",
        "unmute",
        "untimeout",
        "mp",
        "move",
        "moveall",
        "warn",
        "wl",
        "unwl",
        "role",
        "bl",
        "unbl",
        "lock",
        "unlock",
        "managemembres",
        "gstart",
        "gend",
        "greroll",
    }
    if cmd in staff_cmds:
        if not member or not is_staff(member):
            await message.reply("❌ Staff uniquement.")
            return

    # ===== ping
    if cmd == "ping":
        await message.channel.send("pong 🏓")
        return

    # ===== clear
    if cmd in ("clear", "purge"):
        if len(args) != 1 or not args[0].isdigit():
            await message.reply("✅ Utilisation : `!clear 10`")
            return
        n = max(1, min(100, int(args[0])))
        deleted = await message.channel.purge(limit=n + 1)
        count = max(0, len(deleted) - 1)

        e = fx_embed(guild, "Moderation — Clear", "🧼", C_NEON_BLUE)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Channel", value=message.channel.mention, inline=True)
        e.add_field(name="Count", value=f"`{count}`", inline=True)
        await send_log(guild, e)
        return

    # ===== ban
    if cmd == "ban":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!ban @membre [raison]`")
            return
        target = message.mentions[0]
        reason = " ".join(args[1:]) if len(args) > 1 else "N/A"
        try:
            await target.ban(reason=reason, delete_message_days=0)
        except discord.Forbidden:
            await message.reply("❌ Je ne peux pas ban (permissions/rôle).")
            return

        e = fx_embed(guild, "Moderation — Ban", "🔨", C_NEON_RED)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Target", value=f"{target}\n`{target.id}`", inline=True)
        e.add_field(name="Reason", value=reason, inline=False)
        await send_log(guild, e)
        await message.reply("✅ Ban effectué.")
        return

    # ===== unban <id>
    if cmd == "unban":
        if not args or not args[0].isdigit():
            await message.reply("✅ Utilisation : `!unban <id>`")
            return
        uid = int(args[0])
        try:
            user = await client.fetch_user(uid)
            await guild.unban(user, reason=f"Unban by {member}")  # type: ignore
        except Exception:
            await message.reply("❌ Unban impossible (id invalide ou pas banni).")
            return

        e = fx_embed(guild, "Moderation — Unban", "🔓", C_NEON_BLUE)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="User ID", value=f"`{uid}`", inline=True)
        await send_log(guild, e)
        await message.reply("✅ Unban effectué.")
        return

    # ===== kick
    if cmd == "kick":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!kick @membre [raison]`")
            return
        target = message.mentions[0]
        reason = " ".join(args[1:]) if len(args) > 1 else "N/A"
        try:
            await target.kick(reason=reason)
        except discord.Forbidden:
            await message.reply("❌ Je ne peux pas kick (permissions/rôle).")
            return

        e = fx_embed(guild, "Moderation — Kick", "👢", C_NEON_ORANGE)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Target", value=f"{target}\n`{target.id}`", inline=True)
        e.add_field(name="Reason", value=reason, inline=False)
        await send_log(guild, e)
        await message.reply("✅ Kick effectué.")
        return

    # ===== mute/timeout
    if cmd in ("mute", "timeout"):
        if not message.mentions or len(args) < 2 or not args[1].isdigit():
            await message.reply("✅ Utilisation : `!mute @membre <minutes> [raison]`")
            return
        target = message.mentions[0]
        minutes = max(1, min(10080, int(args[1])))
        reason = " ".join(args[2:]) if len(args) > 2 else "N/A"
        try:
            until = discord.utils.utcnow() + timedelta(minutes=minutes)
            await target.edit(timed_out_until=until, reason=reason)
        except discord.Forbidden:
            await message.reply("❌ Je ne peux pas timeout (permissions/rôle).")
            return

        e = fx_embed(guild, "Moderation — Timeout", "🔇", C_NEON_ORANGE)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Target", value=f"{target.mention}\n`{target.id}`", inline=True)
        e.add_field(name="Duration", value=f"`{minutes} min`", inline=True)
        e.add_field(name="Reason", value=reason, inline=False)
        await send_log(guild, e)
        await message.reply("✅ Timeout appliqué.")
        return

    # ===== unmute/untimeout
    if cmd in ("unmute", "untimeout"):
        if not message.mentions:
            await message.reply("✅ Utilisation : `!unmute @membre`")
            return
        target = message.mentions[0]
        try:
            await target.edit(timed_out_until=None, reason=f"Untimeout by {member}")
        except discord.Forbidden:
            await message.reply("❌ Je ne peux pas untimeout.")
            return

        e = fx_embed(guild, "Moderation — Untimeout", "🔊", C_NEON_BLUE)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="Target", value=f"{target.mention}\n`{target.id}`", inline=True)
        await send_log(guild, e)
        await message.reply("✅ Untimeout effectué.")
        return

    # ===== mp
    if cmd == "mp":
        if not message.mentions or len(args) < 2:
            await message.reply("✅ Utilisation : `!mp @membre <message...>`")
            return
        target = message.mentions[0]
        text = " ".join(args[1:])
        try:
            await target.send(text)
        except discord.Forbidden:
            await message.reply("❌ Impossible d’envoyer un DM (DM fermés).")
            return

        e = fx_embed(guild, "Admin — MP Sent", "✉️", C_NEON_BLUE)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)
        e.add_field(name="To", value=f"{target.mention}\n`{target.id}`", inline=True)
        e.add_field(name="Message", value=(text[:900] + "…" if len(text) > 900 else text), inline=False)
        await send_log(guild, e)
        await message.reply("✅ DM envoyé.")
        return

    # ===== move @member #vocal
    if cmd == "move":
        if not message.mentions or not message.channel_mentions:
            await message.reply("✅ Utilisation : `!move @membre #vocal`")
            return
        target = message.mentions[0]
        voice_ch = message.channel_mentions[0]
        if not isinstance(voice_ch, discord.VoiceChannel):
            await message.reply("❌ Le salon mentionné doit être un vocal.")
            return
        try:
            await target.move_to(voice_ch, reason=f"Move by {member}")
        except discord.Forbidden:
            await message.reply("❌ Je ne peux pas déplacer (permission Move Members).")
            return
        await message.reply(f"✅ {target.mention} déplacé vers {voice_ch.mention}.")
        return

    # ===== moveall @user (move target to staff's current voice)
    if cmd == "moveall":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!moveall @membre`")
            return
        target = message.mentions[0]
        if not member.voice or not member.voice.channel:
            await message.reply("❌ Tu dois être en vocal.")
            return
        if not target.voice or not target.voice.channel:
            await message.reply("❌ La personne n’est pas en vocal.")
            return
        try:
            await target.move_to(member.voice.channel, reason=f"Move by {member}")
        except discord.Forbidden:
            await message.reply("❌ Je ne peux pas déplacer (permission Move Members).")
            return
        await message.reply("✅ Déplacement effectué.")
        return

    # ===== warn
    if cmd == "warn":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!warn @membre [raison]`")
            return
        target = message.mentions[0]
        reason = " ".join(args[1:]) if len(args) > 1 else "Aucune raison"
        r = await warn_add(guild, target, member, reason)  # type: ignore
        if r == 3:
            await message.reply("✅ Warn ajouté. **3 warns => TO 24h appliqué** (warns reset).")
        elif r == 999:
            await message.reply("⚠️ Warn ajouté, mais **timeout impossible**.")
        else:
            await message.reply(f"✅ Warn ajouté. (`{r}/3`)")
        return

    # ===== automod whitelist
    if cmd == "wl":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!wl @membre`")
            return
        target = message.mentions[0]
        db_wl_add(guild.id, target.id, member.id)  # type: ignore
        await message.reply(f"✅ {target.mention} est **whitelist automod**.")
        return

    if cmd == "unwl":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!unwl @membre`")
            return
        target = message.mentions[0]
        db_wl_remove(guild.id, target.id)
        await message.reply(f"✅ {target.mention} n'est plus whitelist.")
        return

    # ===== lock/unlock (global)
    if cmd in ("lock", "unlock"):
        ch = message.channel_mentions[0] if message.channel_mentions else message.channel
        if not isinstance(ch, discord.TextChannel):
            await message.reply("❌ Cette commande fonctionne sur un salon texte.")
            return
        ow = ch.overwrites_for(guild.default_role)
        ow.send_messages = (False if cmd == "lock" else None)
        try:
            await ch.set_permissions(guild.default_role, overwrite=ow, reason=f"{cmd} by {member}")
        except discord.Forbidden:
            await message.reply("❌ Je n'ai pas la permission de gérer les permissions du salon.")
            return
        await message.reply(f"✅ Salon {'verrouillé' if cmd=='lock' else 'déverrouillé'} : {ch.mention}")
        return

    # ===== role add (safe)
    if cmd == "role":
        if not message.mentions or not message.role_mentions:
            await message.reply("✅ Utilisation : `!role @membre @Role [raison]`")
            return
        target = message.mentions[0]
        role = message.role_mentions[0]

        if is_dangerous_role(role):
            await message.reply("❌ Tu ne peux pas attribuer ce rôle (dangereux).")
            return

        me = guild.me
        if me is None or me.top_role <= role:
            await message.reply("❌ Je ne peux pas ajouter ce rôle (mon rôle est en dessous).")
            return

        if member.top_role <= role:  # type: ignore
            await message.reply("❌ Tu ne peux pas attribuer ce rôle (ton rôle est en dessous).")
            return

        reason = " ".join(args[2:]) if len(args) > 2 else "N/A"
        try:
            await target.add_roles(role, reason=f"Role added by {member}: {reason}")
        except discord.Forbidden:
            await message.reply("❌ Je n'ai pas la permission `Manage Roles`.")
            return
        except discord.HTTPException:
            await message.reply("❌ Erreur Discord en ajoutant le rôle.")
            return

        e = fx_embed(guild, "Moderation — Role Added", "🏷️", C_NEON_GREEN)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)  # type: ignore
        e.add_field(name="Target", value=f"{target.mention}\n`{target.id}`", inline=True)
        e.add_field(name="Role", value=f"{role.mention}\n`{role.id}`", inline=True)
        e.add_field(name="Reason", value=reason, inline=False)
        await send_log(guild, e)

        await message.reply(f"✅ Rôle {role.mention} ajouté à {target.mention}.")
        return

    # ===== blacklist
    if cmd == "bl":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!bl @membre [raison]`")
            return
        target = message.mentions[0]
        reason = " ".join(args[1:]) if len(args) > 1 else "N/A"

        role = guild.get_role(BLACKLIST_ROLE_ID)
        if not role:
            await message.reply("❌ BLACKLIST_ROLE_ID invalide.")
            return

        db_blacklist_add(target.id, reason, member.id)  # type: ignore
        try:
            await target.add_roles(role, reason=f"Blacklist: {reason}")
        except discord.Forbidden:
            await message.reply("❌ Je ne peux pas ajouter le rôle blacklist.")
            return

        e = fx_embed(guild, "Blacklist — Added", "⛔", C_NEON_RED)
        e.add_field(name="Blacklisted", value=f"{target.mention}\n`{target.id}`", inline=True)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)  # type: ignore
        e.add_field(name="Reason", value=reason, inline=False)
        await send_log(guild, e)
        await message.reply("✅ Blacklist appliquée.")
        return

    if cmd == "unbl":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!unbl @membre`")
            return
        target = message.mentions[0]
        role = guild.get_role(BLACKLIST_ROLE_ID)

        db_blacklist_remove(target.id)
        if role:
            try:
                await target.remove_roles(role, reason=f"Unblacklist by {member}")
            except discord.Forbidden:
                pass

        e = fx_embed(guild, "Blacklist — Removed", "✅", C_NEON_GREEN)
        e.add_field(name="User", value=f"{target.mention}\n`{target.id}`", inline=True)
        e.add_field(name="By", value=f"{member.mention}\n`{member.id}`", inline=True)  # type: ignore
        await send_log(guild, e)
        await message.reply("✅ Unblacklist.")
        return

    # ===== manage panel (SANS ROLES)
    if cmd == "managemembres":
        if not message.mentions:
            await message.reply("✅ Utilisation : `!managemembres @membre`")
            return
        target = message.mentions[0]
        e = fx_embed(guild, "Panel Modération", "🧰", C_NEON_BLUE)
        e.add_field(name="Membre", value=f"{target.mention}\n`{target.id}`", inline=True)
        e.add_field(name="Warns", value=f"`{db_warn_get(guild.id, target.id)}/3`", inline=True)
        e.add_field(name="AutoMod WL", value="✅" if db_wl_has(guild.id, target.id) else "❌", inline=True)
        await message.channel.send(embed=e, view=ManageMemberView(target.id))
        return

    # ===== giveaways
    if cmd == "gstart":
        if len(args) < 2:
            await message.reply("✅ Utilisation : `!gstart 10m Nitro`")
            return
        try:
            duration = args[0]
            prize = " ".join(args[1:])
            sec = parse_duration_to_seconds(duration)
            end_at = int(time.time()) + sec

            e = discord.Embed(
                title="🎉 GIVEAWAY !",
                description=f"**Prix :** {prize}\nRéagis avec 🎉 pour participer !\n\n⏳ Fin : <t:{end_at}:R>",
                color=C_NEON_BLUE,
            )
            e.set_footer(text=f"Host: {member}", icon_url=member.display_avatar.url)  # type: ignore
            msg = await message.channel.send(embed=e)
            await msg.add_reaction("🎉")

            db_gw_add(guild.id, message.channel.id, msg.id, member.id, prize, end_at)  # type: ignore
            await message.reply(f"✅ Giveaway lancé. (message_id: `{msg.id}`)")
        except Exception:
            await message.reply("❌ Durée invalide. Ex: `10m`, `2h`, `1d`")
        return

    if cmd == "gend":
        if not args or not args[0].isdigit():
            await message.reply("✅ Utilisation : `!gend <message_id>`")
            return
        mid = int(args[0])
        row = db_gw_get(mid)
        if not row:
            await message.reply("❌ Giveaway introuvable.")
            return
        await giveaway_end(int(row[0]), int(row[1]), mid)
        await message.reply("✅ Giveaway terminé.")
        return

    if cmd == "greroll":
        if not args or not args[0].isdigit():
            await message.reply("✅ Utilisation : `!greroll <message_id>`")
            return
        mid = int(args[0])
        row = db_gw_get(mid)
        if not row:
            await message.reply("❌ Giveaway introuvable.")
            return

        gw_guild = client.get_guild(int(row[0]))
        if not gw_guild:
            await message.reply("❌ Guild introuvable.")
            return
        ch = gw_guild.get_channel(int(row[1]))
        if not isinstance(ch, discord.TextChannel):
            await message.reply("❌ Channel introuvable.")
            return
        try:
            msg = await ch.fetch_message(mid)
        except Exception:
            await message.reply("❌ Message giveaway introuvable.")
            return

        w = await giveaway_pick_winner(msg)
        if not w:
            await message.reply("❌ Aucun participant.")
            return
        await message.channel.send(f"🔄 Reroll : nouveau gagnant => {w.mention} 🎉")
        return


client.run(TOKEN)