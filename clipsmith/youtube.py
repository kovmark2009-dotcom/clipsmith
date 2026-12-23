"""Upload finished clips to your own YouTube channel(s) with the Data API.

Stdlib only (urllib + json) — no google client libraries to install.

One-time setup, all on Google's side (see README → "Uploading to YouTube"):
you create an OAuth "Desktop app" client in a Google Cloud project, enable the
YouTube Data API v3, and put the client id + secret in ``.env``. ClipSmith then
runs the consent dance in your browser and keeps the refresh tokens in
``work/youtube.json``.

Several channels, one click apart:
* Google bakes the upload target into the **token** — ``videos.insert`` always
  posts to "the channel associated with the request", and which channel that is
  gets picked on Google's consent screen. There is no ``channelId`` you can set
  on an upload (``onBehalfOfContentOwnerChannel`` is for Content Partners only).
* so connecting twice — and picking the other channel on the consent screen —
  is how you get a second one. Each one is stored side by side and the UI
  switches between them, which just means choosing which token to send.
* the file holds every connection: ``{"accounts": [{"channel_id", "channel_title",
  "access_token", "refresh_token", "expires_at"}, …], "active": "<channel_id>"}``

What the API can and cannot do:
* uploads: 100 per day per project (shared by all your channels), and the clip
  is public/unlisted straight away — an unverified project no longer has to
  upload as private
* creating a channel is NOT an API feature: make it once in YouTube Studio, then
  ClipSmith can post to it
* a channel you only *manage* on someone else's brand account is refused by the
  API — you have to be the owner that signed in
"""
from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = ("https://www.googleapis.com/auth/youtube.upload "
          "https://www.googleapis.com/auth/youtube.readonly")
# a 9:16 clip under 3 minutes is a Short automatically; Gaming is the usual category
DEFAULT_CATEGORY = "20"


class YouTubeError(RuntimeError):
    pass


def _token_path(work_dir: str | Path) -> Path:
    return Path(work_dir) / "youtube.json"


def _post(url: str, payload: dict) -> dict:
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def configured(cfg) -> bool:
    return bool(getattr(cfg, "yt_client_id", "") and getattr(cfg, "yt_client_secret", ""))


def auth_url(cfg, redirect_uri: str) -> str:
    """The consent link to open in the browser. Google sends the code back to us.

    ``prompt=consent`` is what makes Google show the channel picker again, so a
    second connect really can land on a different channel."""
    if not configured(cfg):
        raise YouTubeError("no OAuth client configured — set CLIPSMITH_YT_CLIENT_ID "
                           "and CLIPSMITH_YT_CLIENT_SECRET in .env")
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": cfg.yt_client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",       # we want a refresh token, not a 1-hour token
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": secrets.token_urlsafe(8),
    })


# ------------------------------------------------------- the connection keyring

def _read(work_dir: str | Path) -> dict:
    p = _token_path(work_dir)
    if not p.exists():
        return {}
    try:
        # utf-8-sig: a hand-edited token file from Notepad carries a BOM
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _write(work_dir: str | Path, ring: dict) -> None:
    p = _token_path(work_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(ring, indent=1), encoding="utf-8")


def _ring(work_dir: str | Path) -> dict:
    """Every channel ClipSmith is connected to.

    Older builds kept one bare Google token in this file. That shape is folded
    in here on the fly — and left beside it as ``youtube.json.bak`` — so an
    update never costs anybody a sign-in."""
    raw = _read(work_dir)
    if not raw:
        return {"accounts": [], "active": ""}
    if isinstance(raw.get("accounts"), list):
        return raw
    acc = dict(raw)
    acc.setdefault("channel_id", "")
    acc.setdefault("channel_title", "")
    p = _token_path(work_dir)
    try:
        bak = p.with_name(p.name + ".bak")
        if not bak.exists():
            bak.write_text(p.read_text(encoding="utf-8-sig"), encoding="utf-8")
    except Exception:
        pass                                 # a missing backup is not worth failing over
    ring = {"accounts": [acc], "active": acc["channel_id"]}
    _write(work_dir, ring)
    return ring


def _find(ring: dict, channel_id: str | None) -> dict:
    """Which account to act as: the one asked for, else the active one, else the only one."""
    accs = ring.get("accounts") or []
    if not accs:
        raise YouTubeError("not connected to YouTube yet")
    if channel_id:
        for a in accs:
            if a.get("channel_id") == channel_id:
                return a
        raise YouTubeError("that channel is not connected — connect it first")
    want = ring.get("active") or ""
    for a in accs:
        if a.get("channel_id") == want:
            return a
    return accs[0]


def access_token(cfg, work_dir: str | Path, channel_id: str | None = None) -> str:
    """A valid token for one connection; Google's last 10 minutes are skipped so
    a burst of uploads does not re-authenticate between calls."""
    ring = _ring(work_dir)
    acc = _find(ring, channel_id)
    if not acc.get("refresh_token"):
        raise YouTubeError("not connected to YouTube yet")
    if acc.get("expires_at", 0) > time.time():
        return acc["access_token"]
    try:
        new = _post(TOKEN_URL, {"client_id": cfg.yt_client_id,
                                "client_secret": cfg.yt_client_secret,
                                "grant_type": "refresh_token",
                                "refresh_token": acc["refresh_token"]})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        raise YouTubeError(f"the connection to "
                           f"{acc.get('channel_title') or 'that channel'} expired — connect "
                           f"it again (Google said: {body})") from exc
    new["expires_at"] = time.time() + float(new.get("expires_in", 3600)) - 60
    new["refresh_token"] = acc["refresh_token"]      # Google usually omits it on refresh
    acc.update(new)
    _write(work_dir, ring)
    return acc["access_token"]


def exchange(code: str, cfg, redirect_uri: str, work_dir: str | Path) -> dict:
    """Swap the code Google handed back for tokens, and file them under whichever
    channel this token governs (that is the one picked on the consent screen)."""
    tok = _post(TOKEN_URL, {
        "code": code, "client_id": cfg.yt_client_id, "client_secret": cfg.yt_client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code"})
    if "access_token" not in tok:
        raise YouTubeError(f"Google did not return a token: {tok}")
    tok["expires_at"] = time.time() + float(tok.get("expires_in", 3600)) - 60
    return remember(cfg, work_dir, tok)


def remember(cfg, work_dir: str | Path, tok: dict) -> dict:
    """Add a fresh token to the keyring and make it the one uploads go to.

    The token is filed under a placeholder first because finding out which
    channel it governs needs the token to already be reachable."""
    ring = _ring(work_dir)
    acc = dict(tok)
    acc["channel_id"] = acc.get("channel_id") or ("pending-" + secrets.token_hex(3))
    acc.setdefault("channel_title", "")
    ring["accounts"] = list(ring.get("accounts") or []) + [acc]
    ring["active"] = acc["channel_id"]
    _write(work_dir, ring)
    try:
        chans = channels(cfg, work_dir, acc["channel_id"])
    except YouTubeError:
        return acc                            # still connected, name unknown for now
    if not chans:
        return acc
    acc["channel_id"], acc["channel_title"] = chans[0]["id"], chans[0]["title"]
    if len(chans) > 1:
        acc["also"] = [c["title"] for c in chans[1:]]
    ring = _ring(work_dir)
    # a re-connect of a channel we already had replaces it rather than doubling up
    ring["accounts"] = [a for a in (ring.get("accounts") or [])
                        if a.get("channel_id") not in (acc["channel_id"],)
                        and not str(a.get("channel_id", "")).startswith("pending-")]
    ring["accounts"].append(acc)
    ring["active"] = acc["channel_id"]
    _write(work_dir, ring)
    return acc


def connections(work_dir: str | Path) -> list[dict]:
    return list(_ring(work_dir).get("accounts") or [])


def set_active(work_dir: str | Path, channel_id: str) -> str:
    ring = _ring(work_dir)
    _find(ring, channel_id)                   # raises if we have never connected it
    ring["active"] = channel_id
    _write(work_dir, ring)
    return channel_id


def forget(work_dir: str | Path, channel_id: str) -> int:
    """Drop one connection. The other channels keep their tokens."""
    ring = _ring(work_dir)
    _find(ring, channel_id)                     # a typo'd id should say so, not "done"
    before = list(ring.get("accounts") or [])
    ring["accounts"] = [a for a in before if a.get("channel_id") != channel_id]
    if not ring["accounts"] and before:
        raise YouTubeError("that is the only channel connected — there would be "
                           "nothing left to upload with")
    if ring.get("active") == channel_id:
        ring["active"] = ring["accounts"][0].get("channel_id", "")
    _write(work_dir, ring)
    return len(before) - len(ring["accounts"])


def _fill_titles(cfg, work_dir: str | Path, ring: dict) -> bool:
    """Name any connection we filed before we could ask Google who it is."""
    changed = False
    for a in ring.get("accounts") or []:
        if a.get("channel_title") and not str(a.get("channel_id", "")).startswith("pending-"):
            continue
        old = a.get("channel_id")
        try:
            chans = channels(cfg, work_dir, old)
        except YouTubeError:
            continue
        if not chans:
            continue
        a["channel_id"], a["channel_title"] = chans[0]["id"], chans[0]["title"]
        if ring.get("active") == old:
            ring["active"] = a["channel_id"]
        changed = True
    if changed:
        seen, keep = set(), []
        for a in reversed(ring["accounts"]):          # newest wins on a clash
            if a.get("channel_id") in seen:
                continue
            seen.add(a.get("channel_id"))
            keep.append(a)
        ring["accounts"] = list(reversed(keep))
        _write(work_dir, ring)
    return changed


def connect_state(cfg, work_dir: str | Path) -> dict:
    ring = _ring(work_dir)
    if _fill_titles(cfg, work_dir, ring):
        ring = _ring(work_dir)
    accs = ring.get("accounts") or []
    act = ring.get("active") or (accs[0].get("channel_id", "") if accs else "")
    chans = [{"id": a.get("channel_id", ""),
              "title": a.get("channel_title") or "a channel",
              "active": a.get("channel_id", "") == act,
              "expires_at": a.get("expires_at"),
              "also": a.get("also") or []} for a in accs]
    return {"configured": configured(cfg), "connected": bool(accs),
            "channels": chans, "active": act,
            "expires_at": next((a.get("expires_at") for a in accs
                                if a.get("channel_id") == act), None),
            "note": "" if configured(cfg) else
                    "set CLIPSMITH_YT_CLIENT_ID / _SECRET in .env to enable uploads"}


# ------------------------------------------------------------------ the API calls

def _api(path: str, cfg, work_dir, params: dict | None = None, method: str = "GET",
         body: dict | None = None, channel_id: str | None = None) -> dict:
    params = dict(params or {})
    url = f"{API}/{path}?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + access_token(cfg, work_dir, channel_id),
        "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise YouTubeError(_api_error(exc)) from exc


def _api_error(exc: urllib.error.HTTPError) -> str:
    raw = exc.read().decode("utf-8", "replace")
    try:
        msg = json.loads(raw)["error"]["message"]
    except Exception:
        msg = raw[:200]
    if exc.code == 403 and "quotaExceeded" in raw:
        return "YouTube upload quota for today is used up (100 uploads/day per project)"
    if exc.code in (401, 403):
        return f"YouTube refused the request: {msg}"
    return f"YouTube error {exc.code}: {msg}"


def channels(cfg, work_dir, channel_id: str | None = None) -> list[dict]:
    """The channel(s) one connection can post to."""
    data = _api("channels", cfg, work_dir,
                {"part": "contentDetails,snippet", "mine": "true", "maxResults": 10},
                channel_id=channel_id)
    return [{"id": it["id"],
             "title": it["snippet"].get("title", ""),
             "uploads": it.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")}
            for it in data.get("items", [])]


def upload(path: str | Path, title: str, description: str = "", tags: list[str] | None = None,
           cfg=None, work_dir: str | Path = "work", privacy: str = "public",
           category: str = DEFAULT_CATEGORY, notify: bool = True,
           channel_id: str | None = None) -> dict:
    """Resumable upload of one mp4, to one connected channel. Returns {id, url, title}."""
    src = Path(path)
    if not src.exists():
        raise YouTubeError(f"no such file: {src}")
    if not configured(cfg):
        raise YouTubeError("no OAuth client configured")

    meta = {
        "snippet": {"title": title[:100], "description": description[:4900],
                    "tags": [t[:30] for t in (tags or [])][:15],
                    "categoryId": category},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False,
                   "notifySubscribers": bool(notify)},
        "contentDetails": {"selfDeclaredMadeForKids": False},
    }
    size = src.stat().st_size
    hdrs = {"Authorization": "Bearer " + access_token(cfg, work_dir, channel_id),
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)}
    q = urllib.parse.urlencode({"uploadType": "resumable", "part": "snippet,status,contentDetails"})
    req = urllib.request.Request(f"{UPLOAD}?{q}", data=json.dumps(meta).encode(),
                                 headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            session = r.headers.get("Location") or r.headers.get("location")
    except urllib.error.HTTPError as exc:
        raise YouTubeError(_api_error(exc)) from exc
    if not session:
        raise YouTubeError("YouTube did not open an upload session")

    with open(src, "rb") as fh:
        blob = fh.read()
    sent, tries = 0, 0
    while sent < len(blob):
        tries += 1
        h = {"Content-Length": str(len(blob) - sent), "Content-Range":
             f"bytes {sent}-{len(blob) - 1}/{len(blob)}",
             "Content-Type": "video/mp4"}
        try:
            with urllib.request.urlopen(urllib.request.Request(session, data=blob[sent:],
                                                               headers=h, method="PUT"),
                                        timeout=600) as r:
                return _done(json.loads(r.read().decode("utf-8", "replace") or "{}"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            if exc.code == 308:                       # keep going from where it stopped
                rng = exc.headers.get("Range")
                sent = int(rng.rsplit("-", 1)[1]) + 1 if rng else sent
            elif exc.code in (500, 502, 503, 504) and tries < 4:
                time.sleep(2 * tries)
            else:
                raise YouTubeError(_api_error(exc)) from exc
        except urllib.error.URLError as exc:
            if tries >= 4:
                raise YouTubeError(f"upload dropped: {exc}") from exc
            time.sleep(2 * tries)
        if tries > 12:
            raise YouTubeError("upload stalled")
    return _done({})


def _done(item: dict) -> dict:
    vid = item.get("id", "")
    return {"id": vid, "url": f"https://youtu.be/{vid}" if vid else "",
            "title": item.get("snippet", {}).get("title", ""),
            "privacy": item.get("status", {}).get("privacyStatus", "")}
