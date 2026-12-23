"""Look up Twitch channels for the live-mode search box: does it exist, is it live?

No account, no key needed: a channel page tells us the channel exists (its `og:`
tags carry the profile picture and display name) and Twitch serves a live
thumbnail — redirecting to a `404_preview` placeholder for channels that aren't
streaming — which is a dependable live check without any API. That gives a search
box with a LIVE badge as you type.

If you register a free app at dev.twitch.tv and put CLIPSMITH_TWITCH_CLIENT_ID +
CLIPSMITH_TWITCH_CLIENT_SECRET in clipsmith/.env, we use the official Helix API
instead, which additionally gives real prefix search (several channels per
keystroke) and live viewer counts. Without it the box resolves the exact name
you typed, which is all you need to start watching.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import PROJECT_ROOT
from .util import log

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ClipSmith/1.0"
_TIMEOUT = 8.0
_CACHE_TTL = 30.0            # don't hammer Twitch while someone types

_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()
_token: dict = {}            # {"value": str, "exp": epoch}


def _get(url: str, headers: dict | None = None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def _post(url: str) -> str:
    req = urllib.request.Request(url, data=b"", method="POST",
                                 headers={"User-Agent": _UA, "Content-Length": "0"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def _client_creds() -> tuple[str, str]:
    """Client id/secret from the environment or clipsmith/.env ("" when unset)."""
    import os

    from dotenv import dotenv_values
    vals = {}
    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        try:
            vals = {k: (v or "") for k, v in dotenv_values(env_file).items()}
        except Exception:
            vals = {}
    cid = os.environ.get("CLIPSMITH_TWITCH_CLIENT_ID") or vals.get("CLIPSMITH_TWITCH_CLIENT_ID") or ""
    sec = os.environ.get("CLIPSMITH_TWITCH_CLIENT_SECRET") or vals.get("CLIPSMITH_TWITCH_CLIENT_SECRET") or ""
    return cid.strip(), sec.strip()


def _helix_token() -> str | None:
    """App access token, minted once and reused until it expires."""
    cid, sec = _client_creds()
    if not cid or not sec:
        return None
    now = time.time()
    if _token.get("value") and _token.get("exp", 0) > now + 60:
        return _token["value"]
    try:
        q = urllib.parse.urlencode({"client_id": cid, "client_secret": sec,
                                    "grant_type": "client_credentials"})
        data = json.loads(_post(f"https://id.twitch.tv/oauth2/token?{q}"))
        _token["value"] = data["access_token"]
        _token["exp"] = now + float(data.get("expires_in", 3600))
        log.info("twitch: got a Helix app token (search + viewer counts enabled)")
        return _token["value"]
    except Exception as exc:
        log.warning("twitch: Helix token failed (%s) — using the public channel pages",
                    str(exc)[:120])
        return None


def _helix(path: str, params: dict, token: str) -> list[dict]:
    cid, _ = _client_creds()
    url = f"https://api.twitch.tv/helix/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": _UA,
                                               "Client-Id": cid, "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", "replace")).get("data", [])


# ── key-free path: read the public channel page's og: tags ───────────────────
_OG = {k: re.compile(r"<meta[^>]+property=['\"]?og:" + k + r"['\"]?[^>]+content=['\"]([^'\"]*)['\"]",
                     re.I) for k in ("title", "image", "description")}
_OG_ALT = {k: re.compile(r"<meta[^>]+content=['\"]([^'\"]*)['\"][^>]+property=['\"]?og:" + k,
                         re.I) for k in ("title", "image", "description")}
_NAME_RE = re.compile(r"^[a-z0-9_]{3,30}$")
_PREVIEW = "https://static-cdn.jtvnw.net/previews-ttv/live_user_{name}-320x180.jpg"


def _preview_live(name: str) -> bool:
    """Twitch serves a live thumbnail for streaming channels and redirects to its
    `404_preview` placeholder for everyone else — a live check with no key."""
    try:
        req = urllib.request.Request(_PREVIEW.format(name=name), headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
            return "404_preview" not in r.geturl()
    except Exception:
        return False


def _page_info(name: str) -> dict:
    html = _get(f"https://www.twitch.tv/{name}", {"Accept": "text/html"})
    og = {}
    for k, rx in _OG.items():
        m = rx.search(html) or _OG_ALT[k].search(html)
        og[k] = (m.group(1) if m else "").replace("&#39;", "'").replace("&amp;", "&")
    img = og.get("image", "")
    title = og.get("title", "")
    display = title[:-len(" - Twitch")].strip() if title.endswith(" - Twitch") else ""
    exists = bool(display) or "profile_image" in img or "jtv_user_pictures" in img
    live = _preview_live(name)
    return {"name": name, "display_name": display or name, "exists": exists, "live": live,
            "viewers": None, "stream_title": "", "game": "",
            "avatar": img if "jtv_user_pictures" in img or "profile_image" in img else "",
            "preview": _PREVIEW.format(name=name) if live else ""}


def _helix_info(name: str, token: str) -> dict:
    users = _helix("users", {"login": name}, token)
    if not users:
        return {"name": name, "display_name": name, "exists": False, "live": False,
                "viewers": None, "stream_title": "", "game": "", "avatar": "", "preview": ""}
    u = users[0]
    out = {"name": u["login"].lower(), "display_name": u["display_name"], "exists": True,
           "live": False, "viewers": None, "stream_title": "", "game": "",
           "avatar": u.get("profile_image_url", ""), "preview": ""}
    streams = _helix("streams", {"user_id": u["id"], "first": 1}, token)
    if streams:
        s = streams[0]
        out.update(live=True, viewers=int(s.get("viewer_count") or 0),
                   stream_title=s.get("title") or "", game=s.get("game_name") or "",
                   preview=_PREVIEW.format(name=out["name"]))
    return out


def channel_info(name: str) -> dict:
    """{name, display_name, exists, live, viewers, stream_title, game, avatar, preview}."""
    name = (name or "").strip().lstrip("#").lower()
    if not _NAME_RE.match(name):
        return {"name": name, "display_name": name, "exists": False, "live": False,
                "viewers": None, "stream_title": "", "game": "", "avatar": "", "preview": ""}
    key = f"c:{name}"
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
    token = _helix_token()
    try:
        info = _helix_info(name, token) if token else _page_info(name)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            info = {"name": name, "display_name": name, "exists": False, "live": False,
                    "viewers": None, "stream_title": "", "game": "", "avatar": "", "preview": ""}
        else:
            raise
    except Exception as exc:
        log.debug("twitch lookup failed for %s: %s", name, str(exc)[:120])
        info = {"name": name, "display_name": name, "exists": None, "live": False,
                "viewers": None, "stream_title": "", "game": "", "avatar": "", "preview": "",
                "error": str(exc)[:120]}
    with _lock:
        _cache[key] = (time.time() + _CACHE_TTL, info)
        if len(_cache) > 200:
            for k in [k for k, (exp, _) in _cache.items() if exp < time.time()][:50]:
                _cache.pop(k, None)
    return info


def suggest(term: str, limit: int = 6) -> dict:
    """Channels matching a prefix. Helix gives real typeahead; without a key we
    resolve the exact name typed (still with its live status)."""
    term = (term or "").strip().lstrip("#").lower()
    if not re.fullmatch(r"[a-z0-9_]{1,30}", term or ""):
        return {"mode": "none", "results": []}
    token = _helix_token()
    if token:
        try:
            rows = _helix("search/channels", {"query": term, "first": max(1, min(limit, 10))}, token)
            out = []
            for r in rows[:limit]:
                out.append({"name": r["broadcaster_login"].lower(),
                            "display_name": r.get("display_name") or r["broadcaster_login"],
                            "exists": True, "live": bool(r.get("is_live")),
                            "viewers": int(r["viewer_count"]) if r.get("viewer_count") else None,
                            "stream_title": r.get("title") or "", "game": r.get("game_name") or "",
                            "avatar": "",
                            "preview": (_PREVIEW.format(name=r["broadcaster_login"].lower())
                                        if r.get("is_live") else "")})
            return {"mode": "helix", "results": out}
        except Exception as exc:
            log.warning("twitch search failed (%s) — falling back to exact name", str(exc)[:120])
    if len(term) < 3:
        return {"mode": "exact", "results": []}
    info = channel_info(term)
    return {"mode": "exact", "results": [info] if info.get("exists") else []}
