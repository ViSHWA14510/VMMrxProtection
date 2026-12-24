"""
VMMrx Protection Bot — Telegram bot for generating protected links.
Direct (Cloudflare-only) mode, bulk generation, admin-based user
authorization, and force subscribe.
"""

import os
import sys
import asyncio
import random
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.helpers import escape_markdown
from db import (
    is_approved,
    is_admin,
    approve_user,
    revoke_user,
    get_pending_users,
    add_pending_user,
    get_all_users,
    get_user_info,
    save_user,
    add_site,
    get_sites,
    get_site,
    get_default_site,
    delete_site,
    increment_site_links,
    set_user_mode,
    get_user_mode,
    set_active_site,
    get_active_site_id,
    log_link,
    get_user_stats,
    get_recent_links,
    get_global_stats,
    create_tracked_link,
    get_site_views,
)
from generator import generate_direct_link, generate_protected_link

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger(__name__)

BOT_TOKEN = os.environ["BOT_TOKEN"]
# Public URL of THIS bot service (used for the view-counting redirect page).
# Render sets RENDER_EXTERNAL_URL automatically; set PUBLIC_URL to override.
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
FORCE_SUB_CHANNEL = os.environ.get("FORCE_SUB_CHANNEL", "")  # e.g. @yourchannel

# ── /start screen branding ───────────────────────────────────────────────────
BANNER_IMAGE_URL = os.environ.get("BANNER_IMAGE_URL", "")  # banner shown above the welcome text
BOT_NAME          = os.environ.get("BOT_NAME", "VMMrx Protection")
MAINTAINER_NAME   = os.environ.get("MAINTAINER_NAME", "VMMrx Developer")
UPDATES_URL       = os.environ.get("UPDATES_URL", "https://t.me/your_updates_channel")
SUPPORT_URL       = os.environ.get("SUPPORT_URL", "https://t.me/your_support_group")
DASHBOARD_URL     = os.environ.get("DASHBOARD_URL", "")  # leave empty until a real dashboard exists

# ── Protected-link card banner ────────────────────────────────────────────────
# Comma-separated list of image URLs — one is picked at random for each
# "Link Protected Successfully" card. Falls back to a random photo service
# (picsum.photos) when unset, so a different image shows every time.
_CARD_IMAGES_RAW = os.environ.get("CARD_IMAGES", "")
CARD_IMAGES = [u.strip() for u in _CARD_IMAGES_RAW.split(",") if u.strip()]

def pick_card_image() -> str:
    if CARD_IMAGES:
        return random.choice(CARD_IMAGES)
    return f"https://picsum.photos/seed/{random.randint(1, 1_000_000)}/700/400"

# ── Helpers ───────────────────────────────────────────────────────────────────

def extract_urls(text: str) -> list[str]:
    """Extract all valid http/https URLs from text (one per line or space-sep)."""
    urls = []
    for word in text.replace("\n", " ").split():
        word = word.strip()
        if word.startswith("http://") or word.startswith("https://"):
            urls.append(word)
    return urls

def escape(text: str) -> str:
    """Escape MarkdownV2 special characters."""
    for ch in r"\_*[]()~`>#+-=|{}.!":
        text = text.replace(ch, f"\\{ch}")
    return text

# ── Small-caps unicode text style (used on link protection cards) ────────────
_SMALLCAPS_MAP = {
    "a": "ᴀ", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "ᴇ", "f": "ꜰ", "g": "ɢ",
    "h": "ʜ", "i": "ɪ", "j": "ᴊ", "k": "ᴋ", "l": "ʟ", "m": "ᴍ", "n": "ɴ",
    "o": "ᴏ", "p": "ᴘ", "q": "Q", "r": "ʀ", "s": "ꜱ", "t": "ᴛ", "u": "ᴜ",
    "v": "ᴠ", "w": "ᴡ", "x": "x", "y": "ʏ", "z": "ᴢ",
}

def smallcaps(text: str) -> str:
    """Convert a string to small-caps unicode style (letters only; digits,
    punctuation, and spacing are left untouched)."""
    return "".join(_SMALLCAPS_MAP.get(ch.lower(), ch) for ch in text)

def bold_all(text: str) -> str:
    """Make every non-empty line of a MarkdownV2 message bold.
    Strips any existing single '*' bold markers first (MarkdownV2 can't
    nest bold-in-bold), then wraps each line in a single *...* pair.
    Leaves blank lines untouched so spacing is preserved."""
    out_lines = []
    for line in text.split("\n"):
        if line.strip() == "":
            out_lines.append(line)
            continue
        stripped = line.replace("*", "")
        out_lines.append(f"*{stripped}*")
    return "\n".join(out_lines)

# ── UI constants ──────────────────────────────────────────────────────────────
DIVIDER = "▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬"

# ── Shared screen builders (keep /start, /help, and their button versions
#    perfectly in sync so the UI never drifts between screens) ────────────────

def build_welcome_text(user, context: ContextTypes.DEFAULT_TYPE) -> str:
    sc = lambda s: escape(smallcaps(s))
    first_name = escape(user.first_name or "there")
    bot_name = escape(BOT_NAME.upper())
    maintainer = escape(MAINTAINER_NAME)

    lines = [
        f"👋 {sc('Hello')} *{first_name}*,",
        "",
        f"🚀 {sc('Welcome to')} *{bot_name}*",
        "",
        f"🔒 *{sc('The ultimate link protection system')}*",
        sc("Secure your links and block all bypass attempts instantly with our advanced security layers."),
        "",
        f"✨ *{sc('Core features:')}*",
        f"🛡️ {sc('Advanced anti-bypass shield')}",
        f"⚡ {sc('Lightning fast & seamless UX')}",
        f"📦 {sc('Bulk link processing')}",
    ]

    lines += [
        "",
        f"{sc('Maintained by:')} {maintainer}",
        "",
    ]

    if is_approved(user.id):
        lines.append(f"✅ *{sc('Account approved — just send a link to get started!')}*")
    else:
        lines.append(f"⏳ *{sc('Awaiting admin approval.')}* " + sc("You'll be notified the moment you're approved."))

    return bold_all("\n".join(lines))

def build_home_keyboard(user) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("📣 Updates", url=UPDATES_URL),
            InlineKeyboardButton("💬 Support", url=SUPPORT_URL),
        ],
    ]
    if DASHBOARD_URL:
        rows.append([InlineKeyboardButton("⚙️ Dashboard", url=DASHBOARD_URL)])
    else:
        rows.append([InlineKeyboardButton("⚙️ Dashboard", callback_data="show_dashboard")])
    rows.append([
        InlineKeyboardButton("ℹ️ Help", callback_data="show_help"),
        InlineKeyboardButton("👤 About", callback_data="show_about"),
    ])
    return InlineKeyboardMarkup(rows)

def build_help_text() -> str:
    sc = lambda s: escape(smallcaps(s))
    return bold_all("\n".join([
        f"📖 *{sc('Help & Guide')}*",
        DIVIDER,
        f"*🛡️ {sc('Direct Protect')}*",
        sc("Send any link and I'll wrap it in Cloudflare protection."),
        f"{sc('You get:')} `Original` → `Protected link`",
        "",
        f"*📦 {sc('Bulk Mode')}*",
        sc("Paste multiple URLs (one per line) — all are processed together."),
        "",
        DIVIDER,
        f"*📌 {sc('Quick Start')}*",
        f"1️⃣ {sc('Paste one or more links')}",
        f"2️⃣ {sc('Get your protected link(s) instantly')} ⚡",
    ]))

def build_about_text() -> str:
    sc = lambda s: escape(smallcaps(s))
    return bold_all("\n".join([
        f"👤 *{sc('About')}*",
        DIVIDER,
        f"🤖 {sc('Bot')}        →  *{escape(BOT_NAME)}*",
        f"👑 {sc('Maintainer')} →  *{escape(MAINTAINER_NAME)}*",
        f"🛡️ {sc('Purpose')}    →  {sc('Cloudflare-backed link protection')}",
    ]))

def build_dashboard_text() -> str:
    sc = lambda s: escape(smallcaps(s))
    return bold_all("\n".join([
        f"🖥️ *{sc('Dashboard')}*",
        f"🔧 {sc('Manage your links and system')}",
        "",
        sc("Access all premium features and control your protected links from here:"),
        "",
        f"🌐 {sc('Manage supported sites')}",
        f"📊 {sc('View statistics & performance')}",
        f"🕓 {sc('Track your activity')}",
        f"🤖 {sc('Access developer API')}",
        "",
        sc("Everything you need in one place."),
    ]))

def build_dashboard_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🌐 Sites", callback_data="dash_sites"),
            InlineKeyboardButton("📊 Statistics", callback_data="dash_stats"),
        ],
        [
            InlineKeyboardButton("🛡️ Security", callback_data="dash_security"),
            InlineKeyboardButton("🕓 History", callback_data="dash_history"),
        ],
        [
            InlineKeyboardButton("📋 Logs", callback_data="dash_logs"),
            InlineKeyboardButton("⚙️ Settings", callback_data="dash_settings"),
        ],
        [InlineKeyboardButton("🏠 Home", callback_data="go_home")],
    ])

DASHBOARD_SECTIONS = {
    "dash_stats":    ("📊 Statistics", "See link performance, click counts, and usage trends."),
    "dash_security": ("🛡️ Security",   "Review anti-bypass shield status and security settings."),
    "dash_history":  ("🕓 History",    "Track your recent activity and generated links."),
    "dash_logs":     ("📋 Logs",       "Inspect detailed system and request logs."),
    "dash_settings": ("⚙️ Settings",   "Configure your account and bot preferences."),
}

def build_dashboard_section_text(key: str) -> str:
    sc = lambda s: escape(smallcaps(s))
    title, desc = DASHBOARD_SECTIONS[key]
    emoji, label = title.split(" ", 1)
    return bold_all("\n".join([
        f"{emoji} {sc(label)}",
        DIVIDER,
        sc(desc),
        "",
        f"🚧 *{sc('Coming soon.')}*",
    ]))

def build_dashboard_section_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("◀️ Back to Dashboard", callback_data="show_dashboard")],
    ])

# ── Sites Manager ─────────────────────────────────────────────────────────────

# ── Statistics ────────────────────────────────────────────────────────────────

def record_link(user_id: int, url: str, site: dict | None, success: bool, error: str = "", code: str | None = None):
    """Log a link attempt; never let a stats failure break link generation."""
    try:
        log_link(
            user_id, url,
            site["id"] if site else None,
            site["domain"] if site else "",
            success, error, code,
        )
    except Exception as e:
        log.warning(f"Could not record stats: {e}")

def _fmt_ts(ts) -> str:
    return ts.strftime("%d %b %Y, %H:%M UTC") if ts else "—"

def _site_label(domain: str) -> str:
    return site_display_name(domain) if domain else "Direct Protect"

def build_stats_text(user_id: int) -> str:
    sc = lambda s: escape(smallcaps(s))
    st = get_user_stats(user_id)
    rate = f"{(st['success'] / st['total'] * 100):.0f}%" if st["total"] else "—"
    lines = [
        f"📊 {sc('Your Statistics')}",
        DIVIDER,
        f"🔗 {sc('Total links')}: {st['total']}",
        f"✅ {sc('Successful')}: {st['success']}  \\|  ❌ {sc('Failed')}: {st['failed']}",
        f"🎯 {sc('Success rate')}: {escape(rate)}",
        "",
        f"📅 {sc('Today')}: {st['today']}",
        f"🗓️ {sc('Last 7 days')}: {st['week']}",
        f"📆 {sc('Last 30 days')}: {st['month']}",
        "",
        f"🛡️ {sc('Direct protect')}: {st['direct']}",
        f"⚡ {sc('Via shortener')}: {st['shortener']}",
    ]
    lines += [
        "",
        f"👁 {sc('Shortener views')}",
        f"{sc('Total')}: {st['views_total']}  \\|  {sc('Unique')}: {st['views_unique']}",
        f"{sc('Today')}: {st['views_today']}  \\|  {sc('7d')}: {st['views_week']}  \\|  {sc('30d')}: {st['views_month']}",
    ]
    if st["top_links"]:
        lines += ["", f"🔥 {sc('Top links by views')}"]
        for i, tl in enumerate(st["top_links"], 1):
            short = tl["url"] if len(tl["url"]) <= 30 else tl["url"][:27] + "..."
            lines.append(f"{i}\\. {escape(short)} — {tl['views']}")
    if st["top_sites"]:
        lines += ["", f"🌐 {sc('Top sites')}"]
        for i, (domain, n) in enumerate(st["top_sites"], 1):
            lines.append(f"{i}\\. {escape(_site_label(domain))} — {n}")
    lines += ["", f"🕒 {sc('Last activity')}: {escape(_fmt_ts(st['last_ts']))}"]
    return bold_all("\n".join(lines))

def build_stats_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = []
    if is_admin(user_id):
        rows.append([InlineKeyboardButton("🌍 Global Stats", callback_data="stats_global")])
    rows.append([InlineKeyboardButton("◀️ Back to Dashboard", callback_data="show_dashboard")])
    return InlineKeyboardMarkup(rows)

def build_history_text(user_id: int) -> str:
    sc = lambda s: escape(smallcaps(s))
    items = get_recent_links(user_id, 10)
    lines = [f"🕓 {sc('Recent Activity')}", DIVIDER]
    if not items:
        lines.append(sc("No links generated yet. Send me a link to get started."))
    for it in items:
        icon = "✅" if it["success"] else "❌"
        short = it["url"] if len(it["url"]) <= 38 else it["url"][:35] + "..."
        lines.append(f"{icon} {escape(short)}")
        views = f" • 👁 {it['views']}" if it.get("views") is not None else ""
        lines.append(f"   {escape(_site_label(it['site_domain']))}{views} • {escape(_fmt_ts(it['ts']))}")
    return bold_all("\n".join(lines))

def build_global_stats_text() -> str:
    sc = lambda s: escape(smallcaps(s))
    g = get_global_stats()
    lines = [
        f"🌍 {sc('Global Statistics')}",
        DIVIDER,
        f"👥 {sc('Users')}: {g['users_total']}  \\|  ✅ {sc('Approved')}: {g['users_approved']}  \\|  ⏳ {sc('Pending')}: {g['users_pending']}",
        f"🔥 {sc('Active (7d)')}: {g['active_7d']}",
        "",
        f"🔗 {sc('Total links')}: {g['total']}",
        f"✅ {sc('Successful')}: {g['success']}  \\|  ❌ {sc('Failed')}: {g['failed']}",
        f"📅 {sc('Today')}: {g['today']}",
        f"🗓️ {sc('Last 7 days')}: {g['week']}",
        f"📆 {sc('Last 30 days')}: {g['month']}",
        "",
        f"🛡️ {sc('Direct protect')}: {g['direct']}",
        f"⚡ {sc('Via shortener')}: {g['shortener']}",
    ]
    lines += [
        "",
        f"👁 {sc('Shortener views')}",
        f"{sc('Total')}: {g['views_total']}  \\|  {sc('Unique')}: {g['views_unique']}",
        f"{sc('Today')}: {g['views_today']}  \\|  {sc('7d')}: {g['views_week']}  \\|  {sc('30d')}: {g['views_month']}",
    ]
    if g["top_view_sites"]:
        lines += ["", f"📈 {sc('Views by site')}"]
        for i, (domain, n) in enumerate(g["top_view_sites"], 1):
            lines.append(f"{i}\\. {escape(_site_label(domain))} — {n}")
    if g["top_users"]:
        lines += ["", f"🏆 {sc('Top users')}"]
        for i, (name, n) in enumerate(g["top_users"], 1):
            lines.append(f"{i}\\. {escape(name)} — {n}")
    if g["top_sites"]:
        lines += ["", f"🌐 {sc('Top sites')}"]
        for i, (domain, n) in enumerate(g["top_sites"], 1):
            lines.append(f"{i}\\. {escape(_site_label(domain))} — {n}")
    return bold_all("\n".join(lines))


async def generate_tracked(user_id: int, url: str, site: dict | None) -> dict:
    """Generate a protected link. In shortener mode the shortener points to our
    own /r/<code> page, which counts the view and redirects to the real URL."""
    target = None
    code = None
    if site and PUBLIC_URL:
        code = await asyncio.to_thread(create_tracked_link, user_id, site["id"], site["domain"], url)
        target = f"{PUBLIC_URL}/r/{code}"
    data = await generate_protected_link(url, site, shorten_target=target)
    data["track_code"] = code
    return data

def get_selected_site(user_id: int) -> dict | None:
    """Resolves what should be used to protect this user's next link:
    - None            -> direct protect (no shortener), either by explicit
                          choice or because the user has no sites at all.
    - dict            -> the shortener site to shorten through first.

    Honors the user's explicit /mode choice (direct vs shortener) and,
    within shortener mode, their explicitly selected active site --
    falling back to their oldest-added site if none was chosen yet.
    """
    mode = get_user_mode(user_id)
    if mode == "direct":
        return None
    site_id = get_active_site_id(user_id)
    if site_id:
        site = get_site(site_id, user_id)
        if site:
            return site
    return get_default_site(user_id)


def site_display_name(domain: str) -> str:
    """Derive a friendly display name from a site's domain, e.g.
    'https://arolinks.com' -> 'Arolinks'."""
    name = domain.replace("https://", "").replace("http://", "").split("/")[0]
    name = name.split(".")[0]
    return name.capitalize() if name else domain

def build_sites_text(sites: list[dict], user_id: int | None = None) -> str:
    sc = lambda s: escape(smallcaps(s))
    lines = [
        f"🌐 *{sc('Sites Manager')}*",
        "",
        sc("Send a URL to add a new site. Your link will be automatically secured with anti-bypass protection."),
        "",
    ]
    if sites:
        lines += [f"📁 *{sc('Your sites:')}*", sc("Select a site below to view details, or tap ⭐ to switch which one protects your links.")]
    else:
        lines += [f"📁 *{sc('Your sites:')}*", sc("You haven't added any sites yet.")]
    if user_id is not None:
        selected = get_selected_site(user_id)
        mode_label = site_display_name(selected["domain"]) if selected else "Direct Protect (No Shortener)"
        lines += ["", f"⭐ *{sc('Active mode:')}* {escape(mode_label)}"]
    lines += [
        "",
        f"⚠️ {sc('Click on a site name to view details and access developer API.')}",
    ]
    return bold_all("\n".join(lines))

def build_sites_keyboard(sites: list[dict], user_id: int | None = None) -> InlineKeyboardMarkup:
    active_site_id = get_active_site_id(user_id) if user_id is not None else None
    active_mode = get_user_mode(user_id) if user_id is not None else "shortener"
    # If no explicit active site was chosen, the oldest site is the implicit default.
    if active_mode == "shortener" and not active_site_id and sites:
        active_site_id = sites[0]["id"]

    rows = []
    for i, s in enumerate(sites, 1):
        is_active = active_mode == "shortener" and s["id"] == active_site_id
        label = f"🔗 {i}. {site_display_name(s['domain'])}"
        activate_label = "✅ Activate" if is_active else "Activate"
        rows.append([
            InlineKeyboardButton(label, callback_data=f"site_view:{s['id']}"),
            InlineKeyboardButton(activate_label, callback_data=f"site_use:{s['id']}"),
        ])

    direct_is_active = active_mode == "direct"
    direct_activate_label = "✅ Activate" if direct_is_active else "Activate"
    rows.append([
        InlineKeyboardButton("🛡️ Direct Protect (No Shortener)", callback_data="site_info_direct"),
        InlineKeyboardButton(direct_activate_label, callback_data="site_use_direct"),
    ])
    rows.append([InlineKeyboardButton("➕ Add Shortener", callback_data="site_add")])
    rows.append([InlineKeyboardButton("🖥️ Back to Dashboard", callback_data="show_dashboard")])
    return InlineKeyboardMarkup(rows)

def clean_domain_display(domain: str) -> str:
    """Strip scheme for display, e.g. 'https://arolinks.com' -> 'arolinks.com'."""
    return domain.replace("https://", "").replace("http://", "").rstrip("/")

def build_site_detail_text(site: dict) -> str:
    sc = lambda s: escape(smallcaps(s))
    name = site_display_name(site["domain"])
    domain_display = clean_domain_display(site["domain"])
    added_on = (site.get("created_at") or "").replace("T", " ")
    links_count = site.get("links_count", 0)
    return bold_all("\n".join([
        f"🌐 *{sc('Site Details')}*",
        DIVIDER,
        f"📄 {sc('Information about your selected site:')}",
        "",
        f"🏷️ *{sc('Name')}*",
        escape(name),
        f"🔗 *{sc('URL')}*",
        escape(domain_display),
        f"🔑 *{sc('API Key')}*",
        escape(site["api_key"]),
        f"📅 *{sc('Added On')}*",
        escape(added_on),
        f"📊 *{sc('Total Links Created')}*",
        str(links_count),
        f"👁 *{sc('Total Views')}*",
        str(get_site_views(site["id"])),
        "",
        f"🟢 *{sc('Status: Active & Protected')}*",
    ]))

def build_site_detail_keyboard(site_id: int, is_active: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if not is_active:
        rows.append([InlineKeyboardButton("⭐ Set as Active Shortener", callback_data=f"site_use:{site_id}")])
    rows.append([
        InlineKeyboardButton("🤖 Developer API", callback_data=f"site_devapi:{site_id}"),
        InlineKeyboardButton("🗑️ Delete Site", callback_data=f"site_delete:{site_id}"),
    ])
    rows.append([InlineKeyboardButton("◀️ Back to Sites", callback_data="dash_sites")])
    return InlineKeyboardMarkup(rows)

def build_site_devapi_text(site: dict) -> str:
    sc = lambda s: escape(smallcaps(s))
    domain_display = clean_domain_display(site["domain"])
    return bold_all("\n".join([
        f"🤖 *{sc('Developer API')}*",
        DIVIDER,
        f"🌐 {sc('Site')} → *{escape(site_display_name(site['domain']))}*",
        "",
        sc("Use this endpoint to shorten a link with your key:"),
        f"`https://{escape(domain_display)}/api?api={escape(site['api_key'])}&url=YOUR_URL&format=json`",
        "",
        sc("This site is used automatically to shorten your links before Cloudflare protection."),
    ]))

def build_site_devapi_keyboard(site_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("◀️ Back to Site", callback_data=f"site_view:{site_id}")],
    ])

# ── "Link Protected Successfully" card (single-link flow) ──────────────────

def _truncate_url(url: str, limit: int = 55) -> str:
    return url if len(url) <= limit else url[:limit].rstrip() + "..."

def build_link_card_text(user, site_name: str, original_url: str, secure_url: str, removed: bool = False) -> str:
    first_name = escape(user.first_name or "there")
    sc = lambda s: escape(smallcaps(s))
    lines = [
        f"✅ *{sc('Link Protected Successfully!')}*" if not removed else f"🗑️ *{sc('Link Removed')}*",
        "",
        f"👤 *{sc('User:')}* {first_name}",
        f"🌐 *{sc('Site:')}* {escape(site_name)}",
        "",
        f"🔗 *{sc('Original Link:')}*",
        escape(_truncate_url(original_url)),
        "",
        f"🛡️ *{sc('Secure Link:')}*",
        f"`{escape(secure_url)}`" if not removed else f"~{sc('this link has been removed')}~",
        "",
        f"💡 _{sc('This link is fully protected against bypassers.')}_" if not removed
            else f"💡 _{sc('This link is no longer active.')}_",
    ]
    return bold_all("\n".join(lines))

def build_link_card_keyboard(secure_url: str, link_id: str | None = None) -> InlineKeyboardMarkup:
    # NOTE: the Vercel backend (api/direct.js + Upstash Redis) has no delete
    # endpoint, so protected links are permanent — no "Remove Link" button.
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👀 View Link", url=secure_url)],
    ])

def build_bulk_formatted_text(message, url_map: dict[str, str]) -> str:
    """Rebuild the user's original message (text or photo caption) as
    MarkdownV2, preserving whatever formatting (bold/italic/underline/etc.)
    the user used, but with each original URL swapped for its protected
    link. `url_map` maps original_url -> secure_url (only successfully
    protected ones are replaced; failed ones are left as-is)."""
    # Telegram/PTB already knows how to turn the message's entities back
    # into MarkdownV2 source — this is what preserves the user's styling.
    if message.photo:
        md_text = message.caption_markdown_v2 or ""
    else:
        md_text = message.text_markdown_v2 or ""

    for original_url, secure_url in url_map.items():
        old = escape_markdown(original_url, version=2)
        new = escape_markdown(secure_url, version=2)
        md_text = md_text.replace(old, new)

    return md_text

async def _edit_screen(query, text: str, keyboard: InlineKeyboardMarkup):
    """Edit the caption if the message is a photo (banner), otherwise edit the text."""
    try:
        if query.message.photo:
            await query.edit_message_caption(
                caption=text,
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=keyboard,
            )
        else:
            await query.edit_message_text(
                text,
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=keyboard,
            )
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise

# ── Force Subscribe ───────────────────────────────────────────────────────────

async def is_subscribed(bot, user_id: int) -> bool:
    """Returns True if user is member of FORCE_SUB_CHANNEL or no channel is set."""
    if not FORCE_SUB_CHANNEL:
        return True
    try:
        member = await bot.get_chat_member(FORCE_SUB_CHANNEL, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        return False

async def send_force_sub_message(update: Update):
    """Send join prompt with inline buttons."""
    channel = FORCE_SUB_CHANNEL
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{channel.lstrip('@')}")],
        [InlineKeyboardButton("✅ I've Joined", callback_data="check_sub")],
    ])
    sc = lambda s: escape(smallcaps(s))
    joined = sc("I've Joined")
    text = bold_all("\n".join([
        f"🔒 *{sc('One Quick Step')}*",
        DIVIDER,
        sc("Join our channel to unlock the bot."),
        f"👉 {escape(channel)}",
        "",
        f"{sc('Tap')} *✅ {joined}* {sc('once you are in.')}",
    ]))
    await update.effective_message.reply_text(
        text,
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=keyboard,
    )

# ── /start ────────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.username or "", user.full_name or "")

    if not await is_subscribed(context.bot, user.id):
        await send_force_sub_message(update)
        return

    if not await asyncio.to_thread(is_approved, user.id):
        await asyncio.to_thread(add_pending_user, user.id, user.username or "", user.full_name or "")
        await notify_admins_new_user(context, user)

    caption = await asyncio.to_thread(build_welcome_text, user, context)
    keyboard = build_home_keyboard(user)

    if BANNER_IMAGE_URL:
        try:
            await update.message.reply_photo(
                photo=BANNER_IMAGE_URL,
                caption=caption,
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=keyboard,
            )
            return
        except Exception as e:
            log.warning(f"Could not send banner image: {e}")

    await update.message.reply_text(
        caption,
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=keyboard,
    )

# ── /help ─────────────────────────────────────────────────────────────────────

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not await is_subscribed(context.bot, user.id):
        await send_force_sub_message(update)
        return
    if not await asyncio.to_thread(is_approved, user.id):
        await update.message.reply_text("⏳ You're not approved yet. Please wait for admin approval.")
        return

    await update.message.reply_text(build_help_text(), parse_mode=ParseMode.MARKDOWN_V2)

# ── /cancel ───────────────────────────────────────────────────────────────────

async def cmd_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Quick access to switch between shortener sites / direct protect."""
    user = update.effective_user
    sites = await asyncio.to_thread(get_sites, user.id)
    await update.message.reply_text(
        await asyncio.to_thread(build_sites_text, sites, user.id),
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=await asyncio.to_thread(build_sites_keyboard, sites, user.id),
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    had_pending = bool(context.user_data.get("awaiting_site"))
    context.user_data.pop("awaiting_site", None)
    context.user_data.pop("pending_site_domain", None)

    if not had_pending:
        await update.message.reply_text(bold_all("Nothing to cancel\\."), parse_mode=ParseMode.MARKDOWN_V2)
        return

    sites = await asyncio.to_thread(get_sites, user.id)
    await update.message.reply_text(bold_all("❌ Cancelled\\."), parse_mode=ParseMode.MARKDOWN_V2)
    await update.message.reply_text(
        await asyncio.to_thread(build_sites_text, sites, user.id),
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=await asyncio.to_thread(build_sites_keyboard, sites, user.id),
    )

# ── Message handler (URL processing) ─────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.username or "", user.full_name or "")

    if not await is_subscribed(context.bot, user.id):
        await send_force_sub_message(update)
        return

    if not await asyncio.to_thread(is_approved, user.id):
        await update.message.reply_text(
            bold_all("\n".join([
                "⏳ *Pending Approval*",
                DIVIDER,
                "Your account is awaiting admin approval\\.",
                "You'll be notified the moment you're approved\\.",
            ])),
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        await asyncio.to_thread(add_pending_user, user.id, user.username or "", user.full_name or "")
        await notify_admins_new_user(context, user)
        return

    # ── Waiting for a /site domain or API key? Handle that first. ──
    awaiting = context.user_data.get("awaiting_site")
    if awaiting:
        value = (update.message.text or "").strip()

        if awaiting == "domain":
            candidate = value
            if not (candidate.startswith("http://") or candidate.startswith("https://")):
                candidate = f"https://{candidate}"
            # crude sanity check: needs a dot and no spaces to look like a domain
            host = candidate.split("://", 1)[-1]
            if " " in value or "." not in host:
                await update.message.reply_text(
                    bold_all("\n".join([
                        "❌ *That doesn't look like a valid domain\\.*",
                        "Send it again \\(e\\.g\\., `arolinks.com`\\)\\.",
                        "",
                        "_/cancel \\- to cancel this process\\._",
                    ])),
                    parse_mode=ParseMode.MARKDOWN_V2,
                )
                return
            context.user_data["pending_site_domain"] = candidate.rstrip("/")
            context.user_data["awaiting_site"] = "api"
            site_name = site_display_name(candidate)
            await update.message.reply_text(
                bold_all("\n".join([
                    f"🔑 *Send me API key for:* {escape(site_name)}",
                    "",
                    "_/cancel \\- to cancel this process\\._",
                ])),
                parse_mode=ParseMode.MARKDOWN_V2,
            )
            return

        elif awaiting == "api":
            domain = context.user_data.pop("pending_site_domain", "")
            context.user_data.pop("awaiting_site", None)
            if not domain:
                await update.message.reply_text(bold_all("❌ Something went wrong — please tap ➕ Add Shortener again\\."), parse_mode=ParseMode.MARKDOWN_V2)
                return
            new_site_id = await asyncio.to_thread(add_site, user.id, domain, value)
            sites = await asyncio.to_thread(get_sites, user.id)
            new_site = await asyncio.to_thread(get_site, new_site_id, user.id) if new_site_id else None
            new_site_name = site_display_name(new_site["domain"]) if new_site else site_display_name(domain)
            confirm_text = bold_all("\n".join([
                "✅ *Shortener site added\\!*",
                "",
                f"🔗 {escape(new_site_name)}",
                "",
                "Tap ⚡ Activate to start using this shortener, or keep using 🛡️ Direct Protect\\.",
            ]))
            rows = []
            if new_site:
                rows.append([InlineKeyboardButton(f"⚡ Activate {new_site_name}", callback_data=f"site_use:{new_site['id']}")])
            rows.append([InlineKeyboardButton("🛡️ Direct Protect (No Shortener)", callback_data="site_use_direct")])
            await update.message.reply_text(
                confirm_text,
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return

    text = update.message.text or update.message.caption or ""
    urls = extract_urls(text)

    if not urls:
        await update.message.reply_text(
            bold_all("❌ No valid URLs found\\. Please send links starting with `http://` or `https://`\\."),
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        return

    processing_msg = await update.message.reply_text(
        bold_all(f"`⏳ Pʀᴏᴄᴇꜱꜱɪɴɢ​ {len(urls)} ​Lɪɴᴋ​​{'s' if len(urls) > 1 else ''}...`"),
        parse_mode=ParseMode.MARKDOWN_V2,
    )

    site = await asyncio.to_thread(get_selected_site, user.id)

    # ── Single link: rich "Link Protected Successfully" card ──────────────────
    if len(urls) == 1:
        url = urls[0]
        try:
            data = await generate_tracked(user.id, url, site)
            if site:
                await asyncio.to_thread(increment_site_links, site["id"])
            await asyncio.to_thread(record_link, user.id, url, site, True, code=data.get("track_code"))
        except Exception as e:
            log.warning(f"Error processing {url}: {e}")
            await asyncio.to_thread(record_link, user.id, url, site, False, str(e))
            await processing_msg.delete()
            await update.message.reply_text(
                bold_all("\n".join([
                    f"❌ *Failed:* `{escape(url)}`",
                    f"⚠️ {escape(str(e))}",
                ])),
                parse_mode=ParseMode.MARKDOWN_V2,
            )
            return

        await processing_msg.delete()
        secure_url = data.get("short_protected_url") or data["protected_url"]
        site_name = site_display_name(site["domain"]) if site else "Direct Protect"
        caption = build_link_card_text(user, site_name, url, secure_url)
        keyboard = build_link_card_keyboard(secure_url, data["id"])
        try:
            await update.message.reply_photo(
                photo=pick_card_image(),
                caption=caption,
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=keyboard,
            )
        except Exception as e:
            log.warning(f"Could not send link card image: {e}")
            await update.message.reply_text(caption, parse_mode=ParseMode.MARKDOWN_V2, reply_markup=keyboard)
        return

    # ── Bulk (2+ links): reply in the SAME format the user sent ────────────────
    # Every URL found in the user's message is protected, then swapped back
    # into their original text/caption — preserving their exact styling
    # (bold, italic, underline, etc.) and the original photo, if any.

    errors = []
    url_map: dict[str, str] = {}

    for i, url in enumerate(urls, 1):
        try:
            data = await generate_tracked(user.id, url, site)
            if site:
                await asyncio.to_thread(increment_site_links, site["id"])
            await asyncio.to_thread(record_link, user.id, url, site, True, code=data.get("track_code"))
        except Exception as e:
            log.warning(f"Error processing {url}: {e}")
            await asyncio.to_thread(record_link, user.id, url, site, False, str(e))
            errors.append({"index": i, "url": url, "error": str(e)})
            continue

        secure_url = data.get("short_protected_url") or data["protected_url"]
        url_map[url] = secure_url

    await processing_msg.delete()

    formatted_text = build_bulk_formatted_text(update.message, url_map)

    try:
        if update.message.photo:
            await update.message.reply_photo(
                photo=update.message.photo[-1].file_id,
                caption=formatted_text,
                parse_mode=ParseMode.MARKDOWN_V2,
            )
        else:
            await update.message.reply_text(
                formatted_text,
                parse_mode=ParseMode.MARKDOWN_V2,
                disable_web_page_preview=True,
            )
    except Exception as e:
        log.warning(f"Could not send bulk formatted reply: {e}")
        # Fallback: plain text, no MarkdownV2 (in case a stray char broke parsing)
        await update.message.reply_text(formatted_text)

    # Report any failures separately
    for e in errors:
        await update.message.reply_text(
            bold_all("\n".join([
                f"❌ *Failed:* `{escape(e['url'])}`",
                f"⚠️ {escape(e['error'])}",
            ])),
            parse_mode=ParseMode.MARKDOWN_V2,
        )
    return


# ── Admin: notify on new user ─────────────────────────────────────────────────

async def notify_admins_new_user(context: ContextTypes.DEFAULT_TYPE, user):
    from db import get_admin_ids
    admin_ids = get_admin_ids()
    username = f"@{user.username}" if user.username else "No username"
    text = bold_all("\n".join([
        "🔔 *New Access Request*",
        DIVIDER,
        f"👤 Name       →  {escape(user.full_name or 'Unknown')}",
        f"🔖 Username →  {escape(username)}",
        f"🆔 User ID   →  `{user.id}`",
        "",
        f"Use `/approve {user.id}` to grant access\\.",
    ]))
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve", callback_data=f"approve:{user.id}"),
            InlineKeyboardButton("❌ Deny", callback_data=f"deny:{user.id}"),
        ]
    ])
    for admin_id in admin_ids:
        try:
            await context.bot.send_message(
                admin_id, text,
                parse_mode=ParseMode.MARKDOWN_V2,
                reply_markup=keyboard,
            )
        except Exception as e:
            log.warning(f"Could not notify admin {admin_id}: {e}")

# ── Admin commands ────────────────────────────────────────────────────────────

async def cmd_pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sc = lambda s: escape(smallcaps(s))
    if not is_admin(user.id):
        await update.message.reply_text(bold_all(f"🚫 {sc('Admin only command.')}"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    pending = await asyncio.to_thread(get_pending_users)
    if not pending:
        await update.message.reply_text(bold_all(sc("No pending users.")), parse_mode=ParseMode.MARKDOWN_V2)
        return
    lines = [f"⏳ {sc('Pending Users')} \\({len(pending)}\\):\n"]
    buttons = []
    for u in pending:
        uname = f"@{u['username']}" if u.get("username") else sc("No username")
        lines.append(f"👤 {escape(u.get('full_name','Unknown'))} \\| {escape(uname)} \\| `{u['user_id']}`")
        buttons.append([
            InlineKeyboardButton(f"✅ Approve {u['user_id']}", callback_data=f"approve:{u['user_id']}"),
            InlineKeyboardButton(f"❌ Deny {u['user_id']}", callback_data=f"deny:{u['user_id']}"),
        ])
    keyboard = InlineKeyboardMarkup(buttons)
    await update.message.reply_text(
        bold_all("\n".join(lines)),
        parse_mode=ParseMode.MARKDOWN_V2,
        reply_markup=keyboard,
    )

async def cmd_approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sc = lambda s: escape(smallcaps(s))
    if not is_admin(user.id):
        await update.message.reply_text(bold_all(f"🚫 {sc('Admin only command.')}"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    if not context.args:
        await update.message.reply_text(bold_all(f"{sc('Usage:')} `/approve <user_id>`"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(bold_all(sc("Invalid user ID.")), parse_mode=ParseMode.MARKDOWN_V2)
        return
    await asyncio.to_thread(approve_user, target_id)
    info = await asyncio.to_thread(get_user_info, target_id)
    name = escape(info.get("full_name", "Unknown")) if info else str(target_id)
    await update.message.reply_text(
        bold_all(f"✅ {sc('User')} {name} \\(`{target_id}`\\) {sc('has been approved.')}"),
        parse_mode=ParseMode.MARKDOWN_V2,
    )
    try:
        await context.bot.send_message(
            target_id,
            bold_all(
                sc("Your access has been approved!") + "\n\n"
                + sc("You can now generate protected links.") + "\n"
                + sc("Just send me a link to get started.")
            ),
            parse_mode=ParseMode.MARKDOWN_V2,
        )
    except Exception as e:
        log.warning(f"Could not notify user {target_id}: {e}")

async def cmd_revoke(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sc = lambda s: escape(smallcaps(s))
    if not is_admin(user.id):
        await update.message.reply_text(bold_all(f"🚫 {sc('Admin only command.')}"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    if not context.args:
        await update.message.reply_text(bold_all(f"{sc('Usage:')} `/revoke <user_id>`"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(bold_all(sc("Invalid user ID.")), parse_mode=ParseMode.MARKDOWN_V2)
        return
    await asyncio.to_thread(revoke_user, target_id)
    await update.message.reply_text(
        bold_all(f"🚫 {sc('User')} `{target_id}` {sc('access has been revoked.')}"),
        parse_mode=ParseMode.MARKDOWN_V2,
    )
    try:
        await context.bot.send_message(
            target_id,
            "⛔ Your access to this bot has been revoked by an admin.",
        )
    except Exception:
        pass

async def cmd_restart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sc = lambda s: escape(smallcaps(s))
    if not is_admin(user.id):
        await update.message.reply_text(bold_all(f"🚫 {sc('Admin only command.')}"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    await update.message.reply_text(bold_all(sc("Restarting Engine...⏳")), parse_mode=ParseMode.MARKDOWN_V2)
    log.info(f"Restart triggered by admin {user.id}")
    os.execv(sys.executable, [sys.executable] + sys.argv)

# ── Startup notification ──────────────────────────────────────────────────────

async def notify_admins_on_startup(app: Application):
    from db import get_admin_ids
    sc = lambda s: escape(smallcaps(s))
    admin_ids = get_admin_ids()
    for admin_id in admin_ids:
        try:
            await app.bot.send_message(
                admin_id,
                bold_all(sc("Engine restarted successfully!!! 🚀")),
                parse_mode=ParseMode.MARKDOWN_V2,
            )
        except Exception as e:
            log.warning(f"Could not notify admin {admin_id} on startup: {e}")

async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sc = lambda s: escape(smallcaps(s))
    if not is_admin(user.id):
        await update.message.reply_text(bold_all(f"🚫 {sc('Admin only command.')}"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    users = await asyncio.to_thread(get_all_users)
    approved = [u for u in users if u.get("approved")]
    if not approved:
        await update.message.reply_text(bold_all(sc("No approved users yet.")), parse_mode=ParseMode.MARKDOWN_V2)
        return
    lines = [f"👥 {sc('Approved Users')} \\({len(approved)}\\):\n"]
    for u in approved:
        uname = f"@{u['username']}" if u.get("username") else "—"
        lines.append(f"• {escape(u.get('full_name','?'))} \\| {escape(uname)} \\| `{u['user_id']}`")
    await update.message.reply_text(bold_all("\n".join(lines)), parse_mode=ParseMode.MARKDOWN_V2)

async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sc = lambda s: escape(smallcaps(s))
    if is_admin(user.id):
        text = await asyncio.to_thread(build_global_stats_text)
    elif await asyncio.to_thread(is_approved, user.id):
        text = await asyncio.to_thread(build_stats_text, user.id)
    else:
        await update.message.reply_text(bold_all(f"🚫 {sc('You are not approved yet.')}"), parse_mode=ParseMode.MARKDOWN_V2)
        return
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN_V2)

# ── Inline button callbacks ───────────────────────────────────────────────────

OWN_ANSWER = (
    "check_sub", "stats_global", "site_view:", "site_devapi:", "site_delete:",
    "site_use:", "site_use_direct", "site_info_direct", "approve:", "deny:",
)

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    # Telegram accepts one answer per tap. These buttons answer in their own
    # branch (to show a popup); all others are answered right away.
    if not query.data.startswith(OWN_ANSWER):
        await query.answer()

    # ── "I Joined" button for force subscribe ──
    if query.data == "check_sub":
        if await is_subscribed(context.bot, user.id):
            await query.answer()
            await query.edit_message_text(
                bold_all("✅ Thanks for joining\\! You can now use the bot\\.\n\nSend /start to begin\\."),
                parse_mode=ParseMode.MARKDOWN_V2,
            )
        else:
            await query.answer(
                "❌ You haven't joined yet! Please join and try again.",
                show_alert=True,
            )
        return

    # ── Screens reachable from /start (Help, About) ──
    if query.data in ("show_help", "show_about"):
        text = {
            "show_help": build_help_text(),
            "show_about": build_about_text(),
        }[query.data]
        home_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🏠 Home", callback_data="go_home")],
        ])
        await _edit_screen(query, text, home_keyboard)
        return

    # ── Dashboard screen ──
    if query.data == "show_dashboard":
        await _edit_screen(query, build_dashboard_text(), build_dashboard_keyboard())
        return

    # ── Statistics & History (real data) ──
    if query.data == "dash_stats":
        await _edit_screen(query, await asyncio.to_thread(build_stats_text, user.id), build_stats_keyboard(user.id))
        return

    if query.data == "dash_history":
        await _edit_screen(query, await asyncio.to_thread(build_history_text, user.id), build_dashboard_section_keyboard())
        return

    if query.data == "stats_global":
        if not is_admin(user.id):
            await query.answer("🚫 Admins only.", show_alert=True)
            return
        await query.answer()
        await _edit_screen(
            query,
            await asyncio.to_thread(build_global_stats_text),
            InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data="dash_stats")]]),
        )
        return

    # ── Dashboard sub-sections (Statistics, Security, History, Logs, Settings) ──
    if query.data in DASHBOARD_SECTIONS:
        await _edit_screen(
            query,
            build_dashboard_section_text(query.data),
            build_dashboard_section_keyboard(),
        )
        return

    # ── Sites Manager ──
    if query.data == "dash_sites":
        sites = await asyncio.to_thread(get_sites, user.id)
        await _edit_screen(query, await asyncio.to_thread(build_sites_text, sites, user.id), await asyncio.to_thread(build_sites_keyboard, sites, user.id))
        return

    if query.data == "site_add":
        context.user_data["awaiting_site"] = "domain"
        context.user_data.pop("pending_site_domain", None)
        prompt = bold_all("\n".join([
            "📤 *Send me a shortlink URL* \\(e\\.g\\., arolinks\\.com, avbypassbot\\.koyeb\\.app\\)\\.\\.\\.",
            "",
            "_/cancel \\- to cancel this process\\._",
        ]))
        await _edit_screen(query, prompt, None)
        return

    if query.data.startswith("site_view:"):
        site_id = int(query.data.split(":")[1])
        site = await asyncio.to_thread(get_site, site_id, user.id)
        if not site:
            await query.answer("❌ Site not found.", show_alert=True)
            return
        await query.answer()
        selected = await asyncio.to_thread(get_selected_site, user.id)
        is_active = bool(selected and selected["id"] == site_id)
        await _edit_screen(query, await asyncio.to_thread(build_site_detail_text, site), build_site_detail_keyboard(site_id, is_active))
        return

    if query.data.startswith("site_devapi:"):
        site_id = int(query.data.split(":")[1])
        site = await asyncio.to_thread(get_site, site_id, user.id)
        if not site:
            await query.answer("❌ Site not found.", show_alert=True)
            return
        await query.answer()
        await _edit_screen(query, build_site_devapi_text(site), build_site_devapi_keyboard(site_id))
        return

    if query.data.startswith("site_delete:"):
        site_id = int(query.data.split(":")[1])
        await asyncio.to_thread(delete_site, site_id, user.id)
        await query.answer("🗑️ Site deleted.")
        sites = await asyncio.to_thread(get_sites, user.id)
        await _edit_screen(query, await asyncio.to_thread(build_sites_text, sites, user.id), await asyncio.to_thread(build_sites_keyboard, sites, user.id))
        return
        
    if query.data == "site_info_direct":
        await query.answer("🛡️ Direct Protect — links are secured without any shortener.", show_alert=True)
        return

    # ── Select which shortener protects the user's links ──
    if query.data.startswith("site_use:"):
        site_id = int(query.data.split(":")[1])
        site = await asyncio.to_thread(get_site, site_id, user.id)
        if not site:
            await query.answer("❌ Site not found.", show_alert=True)
            return
        await asyncio.to_thread(set_active_site, user.id, site_id)
        await query.answer(f"⭐ Now using {site_display_name(site['domain'])} to shorten your links.")
        sites = await asyncio.to_thread(get_sites, user.id)
        await _edit_screen(query, await asyncio.to_thread(build_sites_text, sites, user.id), await asyncio.to_thread(build_sites_keyboard, sites, user.id))
        return

    # ── Switch to plain protection, no shortener ──
    if query.data == "site_use_direct":
        await asyncio.to_thread(set_user_mode, user.id, "direct")
        await query.answer("🛡️ Now using Direct Protect — links won't be shortened.")
        sites = await asyncio.to_thread(get_sites, user.id)
        await _edit_screen(query, await asyncio.to_thread(build_sites_text, sites, user.id), await asyncio.to_thread(build_sites_keyboard, sites, user.id))
        return

    # ── Home button — go back to start message ──
    if query.data == "go_home":
        await _edit_screen(query, await asyncio.to_thread(build_welcome_text, user, context), build_home_keyboard(user))
        return

    # ── Approve / Deny buttons (admin only) ──
    if not is_admin(user.id):
        await query.answer("🚫 Not authorized.", show_alert=True)
        return

    await query.answer()
    action, target_str = query.data.split(":", 1)
    target_id = int(target_str)
    info = await asyncio.to_thread(get_user_info, target_id)
    name = info.get("full_name", str(target_id)) if info else str(target_id)
    sc = lambda s: escape(smallcaps(s))

    if action == "approve":
        await asyncio.to_thread(approve_user, target_id)
        await query.edit_message_text(
            bold_all(f"✅ {sc('Approved:')} {escape(name)} \\(`{target_id}`\\)"),
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        try:
            await context.bot.send_message(
                target_id,
                bold_all(
                    sc("Your access has been approved!") + "\n\n"
                    + sc("You can now generate protected links.") + "\n"
                    + sc("Just send me a link to get started.")
                ),
                parse_mode=ParseMode.MARKDOWN_V2,
            )
        except Exception:
            pass
    elif action == "deny":
        await asyncio.to_thread(revoke_user, target_id)
        await query.edit_message_text(
            bold_all(f"❌ {sc('Denied:')} {escape(name)} \\(`{target_id}`\\)"),
            parse_mode=ParseMode.MARKDOWN_V2,
        )
        try:
            await context.bot.send_message(
                target_id,
                "⛔ Your access request was denied by an admin.",
            )
        except Exception:
            pass

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    from health import start_health_server
    start_health_server()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .post_init(notify_admins_on_startup)
        .build()
    )

    # Commands
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("mode", cmd_mode))
    app.add_handler(CommandHandler("pending", cmd_pending))
    app.add_handler(CommandHandler("approve", cmd_approve))
    app.add_handler(CommandHandler("revoke", cmd_revoke))
    app.add_handler(CommandHandler("users", cmd_users))
    app.add_handler(CommandHandler("restart", cmd_restart))
    app.add_handler(CommandHandler("stats", cmd_stats))

    # Inline buttons
    app.add_handler(CallbackQueryHandler(
        handle_callback,
        pattern=r"^(approve|deny):\d+$|^check_sub$|^show_help$|^show_about$|^show_dashboard$|^go_home$"
                r"|^stats_global$|^dash_(sites|stats|security|history|logs|settings)$"
                r"|^site_add$|^site_view:\d+$|^site_delete:\d+$|^site_devapi:\d+$"
                r"|^site_use:\d+$|^site_use_direct$|^site_info_direct$",
    ))

    # Messages (plain text, or a photo sent with a link-containing caption)
    app.add_handler(MessageHandler(
        (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
        handle_message,
    ))

    log.info("VMMrx Bot is starting...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
