"""
MongoDB-based persistence for user authorization, admin management, and
user-added shortener sites.
"""

import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from pymongo import MongoClient, ReturnDocument

# ── Connection ────────────────────────────────────────────────────────────────
MONGO_URL = os.environ.get("MONGODB_URI") or os.environ.get("MONGO_URL", "")
DB_NAME   = os.environ.get("MONGO_DB_NAME", "vmmrx_bot")

if not MONGO_URL:
    raise ValueError(
        "MONGODB_URI (or MONGO_URL) env var is not set — a MongoDB "
        "connection string is required."
    )

_client = MongoClient(MONGO_URL)
_db = _client[DB_NAME]

users_col    = _db["users"]
sites_col    = _db["sites"]
counters_col = _db["counters"]
links_col    = _db["links"]
tracked_col  = _db["tracked"]
views_col    = _db["views"]

_lock = threading.Lock()

# ── Speed: short cache + parallel queries ─────────────────────────────────────
# User and site records are read several times per tap. They are kept in memory
# and dropped whenever this bot changes them. Assumes ONE running bot instance.
CACHE_SECONDS = 60
_cache: dict = {}
_generation = 0
_pool = ThreadPoolExecutor(max_workers=16)

def _cached(key, load):
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    generation = _generation
    value = load()
    with _lock:
        if generation == _generation:   # nothing changed while we were reading
            _cache[key] = (time.monotonic() + CACHE_SECONDS, value)
    return value

def _forget():
    global _generation
    with _lock:
        _generation += 1
        _cache.clear()

def _parallel(**jobs) -> dict:
    """Run independent queries at the same time instead of one after another."""
    futures = {name: _pool.submit(job) for name, job in jobs.items()}
    return {name: f.result() for name, f in futures.items()}

def _writes(func):
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        finally:
            _forget()
    return wrapper

def _user_doc(user_id: int) -> dict:
    return _cached(("user", user_id), lambda: users_col.find_one({"user_id": user_id}) or {})

# Admin IDs from env — comma-separated list of Telegram user IDs
_ADMIN_IDS: set[int] = set()
_raw = os.environ.get("ADMIN_IDS", "")
for _part in _raw.split(","):
    _part = _part.strip()
    if _part.isdigit():
        _ADMIN_IDS.add(int(_part))

# ── Init ──────────────────────────────────────────────────────────────────────

def init_db():
    """Create indexes. Mongo creates collections lazily on first insert."""
    users_col.create_index("user_id", unique=True)
    sites_col.create_index("user_id")
    sites_col.create_index("id", unique=True)
    links_col.create_index("user_id")
    links_col.create_index("ts")
    tracked_col.create_index("code", unique=True)
    tracked_col.create_index("user_id")
    views_col.create_index("code")
    views_col.create_index("ts")
    views_col.create_index("user_id")

def _next_site_id() -> int:
    """Atomic auto-increment counter, mimicking SQLite's AUTOINCREMENT id
    so existing callback_data (e.g. 'site_view:123') keeps working."""
    with _lock:
        doc = counters_col.find_one_and_update(
            {"_id": "site_id"},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc["seq"]

def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

init_db()

# ── Admin ─────────────────────────────────────────────────────────────────────

def is_admin(user_id: int) -> bool:
    return user_id in _ADMIN_IDS

def get_admin_ids() -> list[int]:
    return list(_ADMIN_IDS)

# ── User CRUD ─────────────────────────────────────────────────────────────────

def save_user(user_id: int, username: str, full_name: str):
    """Upsert user record (does not change approved/pending status)."""
    doc = _user_doc(user_id)
    if doc and doc.get("username") == username and doc.get("full_name") == full_name:
        return
    users_col.update_one(
        {"user_id": user_id},
        {
            "$set": {"username": username, "full_name": full_name},
            "$setOnInsert": {
                "approved": False,
                "pending": False,
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )
    _forget()

@_writes
def add_pending_user(user_id: int, username: str, full_name: str):
    """Mark user as pending (if not already approved)."""
    existing = users_col.find_one({"user_id": user_id})
    already_approved = bool(existing and existing.get("approved"))
    users_col.update_one(
        {"user_id": user_id},
        {
            "$set": {
                "username": username,
                "full_name": full_name,
                "pending": not already_approved,
            },
            "$setOnInsert": {
                "approved": False,
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )

@_writes
def approve_user(user_id: int):
    users_col.update_one(
        {"user_id": user_id},
        {
            "$set": {"approved": True, "pending": False},
            "$setOnInsert": {
                "username": "",
                "full_name": "",
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )

@_writes
def revoke_user(user_id: int):
    users_col.update_one(
        {"user_id": user_id},
        {"$set": {"approved": False, "pending": False}},
    )

def is_approved(user_id: int) -> bool:
    if is_admin(user_id):
        return True
    return bool(_user_doc(user_id).get("approved"))

def get_pending_users() -> list[dict]:
    docs = users_col.find({"pending": True, "approved": False})
    return [
        {"user_id": d["user_id"], "username": d.get("username", ""), "full_name": d.get("full_name", "")}
        for d in docs
    ]

def get_all_users() -> list[dict]:
    docs = users_col.find().sort("created_at", -1)
    return [
        {
            "user_id": d["user_id"],
            "username": d.get("username", ""),
            "full_name": d.get("full_name", ""),
            "approved": d.get("approved", False),
            "pending": d.get("pending", False),
        }
        for d in docs
    ]

def get_user_info(user_id: int) -> dict | None:
    d = users_col.find_one({"user_id": user_id})
    if not d:
        return None
    return {
        "user_id": d["user_id"],
        "username": d.get("username", ""),
        "full_name": d.get("full_name", ""),
        "approved": d.get("approved", False),
    }

# ── Sites (user-added shortener sites) ────────────────────────────────────────

@_writes
def add_site(user_id: int, domain: str, api_key: str) -> int:
    """Add a new shortener site for a user. Returns the new site's id."""
    site_id = _next_site_id()
    sites_col.insert_one({
        "id": site_id,
        "user_id": user_id,
        "domain": domain.rstrip("/").strip(),
        "api_key": api_key.strip(),
        "links_count": 0,
        "created_at": _now_iso(),
    })
    return site_id

def _site_dict(d: dict) -> dict:
    return {
        "id": d["id"],
        "domain": d["domain"],
        "api_key": d["api_key"],
        "links_count": d.get("links_count", 0),
        "created_at": d.get("created_at", ""),
    }

def get_sites(user_id: int) -> list[dict]:
    """Returns all sites for a user, oldest first (index 1 = first/default site)."""
    return _cached(("sites", user_id), lambda: [
        _site_dict(d) for d in sites_col.find({"user_id": user_id}).sort("id", 1)
    ])

def get_site(site_id: int, user_id: int) -> dict | None:
    return next((s for s in get_sites(user_id) if s["id"] == site_id), None)

def get_default_site(user_id: int) -> dict | None:
    """Returns the user's first-added site (used automatically when protecting links)."""
    sites = get_sites(user_id)
    return sites[0] if sites else None

@_writes
def increment_site_links(site_id: int):
    sites_col.update_one({"id": site_id}, {"$inc": {"links_count": 1}})

@_writes
def delete_site(site_id: int, user_id: int):
    sites_col.delete_one({"id": site_id, "user_id": user_id})
    # If the deleted site was the user's active choice, clear it so we
    # fall back to their oldest remaining site (or direct protect).
    users_col.update_one(
        {"user_id": user_id, "active_site_id": site_id},
        {"$set": {"active_site_id": None}},
    )

# ── Active protection mode (per-user) ──────────────────────────────────────────
# mode: "shortener" (default) -> shorten via the active/default site, then protect
#       "direct"              -> skip shortening, protect the original link only

@_writes
def set_user_mode(user_id: int, mode: str):
    """mode must be 'shortener' or 'direct'."""
    if mode not in ("shortener", "direct"):
        raise ValueError("mode must be 'shortener' or 'direct'")
    users_col.update_one(
        {"user_id": user_id},
        {
            "$set": {"mode": mode},
            "$setOnInsert": {
                "username": "", "full_name": "",
                "approved": False, "pending": False,
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )

def get_user_mode(user_id: int) -> str:
    return _user_doc(user_id).get("mode") or "shortener"

@_writes
def set_active_site(user_id: int, site_id: int):
    """Selects which of the user's shortener sites to use, and switches
    their mode to 'shortener' (in case they were on direct-protect)."""
    users_col.update_one(
        {"user_id": user_id},
        {
            "$set": {"active_site_id": site_id, "mode": "shortener"},
            "$setOnInsert": {
                "username": "", "full_name": "",
                "approved": False, "pending": False,
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )

def get_active_site_id(user_id: int) -> int | None:
    return _user_doc(user_id).get("active_site_id")


# ── Statistics ────────────────────────────────────────────────────────────────

def log_link(user_id: int, url: str, site_id: int | None, site_domain: str,
             success: bool, error: str = "", code: str | None = None):
    """Record one link-generation attempt (success or failure)."""
    links_col.insert_one({
        "user_id": user_id,
        "url": url[:500],
        "site_id": site_id,
        "site_domain": site_domain or "",   # "" means Direct Protect
        "mode": "shortener" if site_id else "direct",
        "success": bool(success),
        "error": (error or "")[:200],
        "code": code,
        "ts": datetime.now(timezone.utc),
    })

def _since(days: int | None):
    """Start of today (UTC) if days == 0, else now minus N days."""
    now = datetime.now(timezone.utc)
    if days == 0:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    return now - timedelta(days=days)

def _count(flt: dict) -> int:
    return links_col.count_documents(flt)

def _top_sites(flt: dict, limit: int = 5) -> list[tuple[str, int]]:
    pipeline = [
        {"$match": {**flt, "success": True}},
        {"$group": {"_id": "$site_domain", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
        {"$limit": limit},
    ]
    return [(d["_id"] or "Direct Protect", d["n"]) for d in links_col.aggregate(pipeline)]

def get_user_stats(user_id: int) -> dict:
    base = {"user_id": user_id}
    ok = {**base, "success": True}
    r = _parallel(
        total=lambda: _count(base),
        success=lambda: _count(ok),
        last=lambda: links_col.find_one(base, sort=[("ts", -1)]),
        today=lambda: _count({**ok, "ts": {"$gte": _since(0)}}),
        week=lambda: _count({**ok, "ts": {"$gte": _since(7)}}),
        month=lambda: _count({**ok, "ts": {"$gte": _since(30)}}),
        direct=lambda: _count({**ok, "mode": "direct"}),
        shortener=lambda: _count({**ok, "mode": "shortener"}),
        top_sites=lambda: _top_sites(base),
        top_links=lambda: _top_tracked(user_id),
    )
    last = r.pop("last")
    return {
        **r,
        "failed": r["total"] - r["success"],
        "last_ts": last["ts"] if last else None,
        **_view_stats(base),
    }

def get_recent_links(user_id: int, limit: int = 10) -> list[dict]:
    docs = list(links_col.find({"user_id": user_id}).sort("ts", -1).limit(limit))
    codes = [d["code"] for d in docs if d.get("code")]
    views = {
        t["code"]: t.get("views", 0)
        for t in (tracked_col.find({"code": {"$in": codes}}) if codes else [])
    }
    return [
        {
            "url": d.get("url", ""),
            "site_domain": d.get("site_domain", ""),
            "success": d.get("success", False),
            "ts": d.get("ts"),
            "views": views.get(d.get("code")),
        }
        for d in docs
    ]

def _top_users() -> list[tuple[str, int]]:
    pipeline = [
        {"$match": {"success": True}},
        {"$group": {"_id": "$user_id", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
        {"$limit": 5},
    ]
    top = list(links_col.aggregate(pipeline))
    users = {u["user_id"]: u for u in users_col.find({"user_id": {"$in": [d["_id"] for d in top]}})}
    result = []
    for d in top:
        u = users.get(d["_id"], {})
        result.append((u.get("full_name") or u.get("username") or str(d["_id"]), d["n"]))
    return result

def get_global_stats() -> dict:
    ok = {"success": True}
    r = _parallel(
        total=lambda: _count({}),
        success=lambda: _count(ok),
        users_total=lambda: users_col.count_documents({}),
        users_approved=lambda: users_col.count_documents({"approved": True}),
        users_pending=lambda: users_col.count_documents({"pending": True, "approved": False}),
        active_7d=lambda: len(links_col.distinct("user_id", {"ts": {"$gte": _since(7)}})),
        top_users=_top_users,
        today=lambda: _count({**ok, "ts": {"$gte": _since(0)}}),
        week=lambda: _count({**ok, "ts": {"$gte": _since(7)}}),
        month=lambda: _count({**ok, "ts": {"$gte": _since(30)}}),
        direct=lambda: _count({**ok, "mode": "direct"}),
        shortener=lambda: _count({**ok, "mode": "shortener"}),
        top_sites=lambda: _top_sites({}),
        top_view_sites=lambda: _top_view_sites({}),
    )
    return {**r, "failed": r["total"] - r["success"], **_view_stats({})}


# ── Shortener view tracking (the "last redirecting page") ─────────────────────
# Flow:  user link -> shortener -> https://<bot>/r/<code> -> real destination
# Every real visit to /r/<code> means a visitor finished the shortener.

def create_tracked_link(user_id: int, site_id: int | None, site_domain: str,
                        target_url: str) -> str:
    """Create a tracking code that redirects to target_url. Returns the code."""
    code = secrets.token_urlsafe(6)
    tracked_col.insert_one({
        "code": code,
        "user_id": user_id,
        "site_id": site_id,
        "site_domain": site_domain or "",
        "target_url": target_url,
        "views": 0,
        "unique_views": 0,
        "created_at": datetime.now(timezone.utc),
    })
    return code

def get_tracked_target(code: str) -> str | None:
    d = tracked_col.find_one({"code": code}, {"target_url": 1})
    return d["target_url"] if d else None

def record_view(code: str, visitor: str, is_bot: bool):
    """Store one visit. Bots/previews are stored but never counted."""
    t = tracked_col.find_one({"code": code})
    if not t:
        return
    unique = False
    if not is_bot:
        unique = views_col.find_one(
            {"code": code, "visitor": visitor, "is_bot": False}, {"_id": 1}
        ) is None
    views_col.insert_one({
        "code": code,
        "user_id": t["user_id"],
        "site_id": t.get("site_id"),
        "site_domain": t.get("site_domain", ""),
        "visitor": visitor,
        "is_bot": is_bot,
        "unique": unique,
        "ts": datetime.now(timezone.utc),
    })
    if not is_bot:
        inc = {"views": 1}
        if unique:
            inc["unique_views"] = 1
        tracked_col.update_one({"code": code}, {"$inc": inc})

def _views_for_code(code: str | None) -> int | None:
    if not code:
        return None
    d = tracked_col.find_one({"code": code}, {"views": 1})
    return d.get("views", 0) if d else None

def _view_stats(flt: dict) -> dict:
    base = {**flt, "is_bot": False}
    def count(extra):
        return lambda: views_col.count_documents({**base, **extra})
    return _parallel(
        views_total=count({}),
        views_unique=count({"unique": True}),
        views_today=count({"ts": {"$gte": _since(0)}}),
        views_week=count({"ts": {"$gte": _since(7)}}),
        views_month=count({"ts": {"$gte": _since(30)}}),
    )

def _top_view_sites(flt: dict, limit: int = 5) -> list[tuple[str, int]]:
    pipeline = [
        {"$match": {**flt, "is_bot": False}},
        {"$group": {"_id": "$site_domain", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
        {"$limit": limit},
    ]
    return [(d["_id"] or "Direct Protect", d["n"]) for d in views_col.aggregate(pipeline)]

def _top_tracked(user_id: int, limit: int = 3) -> list[dict]:
    docs = tracked_col.find({"user_id": user_id, "views": {"$gt": 0}}) \
                      .sort("views", -1).limit(limit)
    return [{"url": d["target_url"], "views": d["views"],
             "unique": d.get("unique_views", 0)} for d in docs]

def get_site_views(site_id: int) -> int:
    return views_col.count_documents({"site_id": site_id, "is_bot": False})
