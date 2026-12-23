"""Post finished clips to your own Instagram as Reels, with the Content Publishing API.

Stdlib only (urllib + json) — nothing extra to install.

One-time setup, all on Meta's side (see README → "Posting to Instagram"): you
create a Business app on the Meta for Developers portal, add the Instagram
product, and put the app id + secret in ``.env``. Your own account can post
straight away while the app sits in Development mode, because you are a role user
of your own app — no App Review, no Business Verification.

What this API can and cannot do:
* Instagram is a **pull** API: the classic flow hands Meta a ``video_url`` and
  *their* servers fetch it, so that file has to be on a public HTTPS URL. The
  newer **resumable upload** (``upload_type=resumable`` → ``rupload.facebook.com``)
  streams the local file instead, no web server needed — but Meta only enables it
  for apps that log in with Facebook Login for Business. ClipSmith tries the
  resumable path first and falls back to ``video_url`` if your app is on the plain
  Instagram-login token (set ``CLIPSMITH_IG_PUBLIC_BASE`` for that).
* the account must be a **professional** account (Business or Creator) — a
  personal account cannot be published to at all
* ~100 API posts per account per 24 h (the docs also say 50 in places; Meta's own
  ``content_publishing_limit`` endpoint is the truth)
* a publish can return an id and still not appear — always poll the container
  status, which is what ``post()`` does here
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GRAPH = "https://graph.facebook.com/v27.0"
IG_GRAPH = "https://graph.instagram.com"
IG_AUTH = "https://api.instagram.com/oauth/authorize"
IG_TOKEN = "https://api.instagram.com/oauth/access_token"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload"
SCOPES = "instagram_business_basic,instagram_business_content_publish"
# Reels: 3 s–15 min, ≤300 MB, up to 1920 px wide — a 1080x1920 export is fine
MAX_BYTES = 300 * 1024 * 1024


class InstagramError(RuntimeError):
    pass


def _token_path(work_dir) -> Path:
    return Path(work_dir) / "instagram.json"


def configured(cfg) -> bool:
    return bool(getattr(cfg, "ig_client_id", "") and getattr(cfg, "ig_client_secret", ""))


def auth_url(cfg, redirect_uri: str) -> str:
    if not configured(cfg):
        raise InstagramError("no OAuth app configured — set CLIPSMITH_IG_CLIENT_ID and "
                             "CLIPSMITH_IG_CLIENT_SECRET in .env")
    return IG_AUTH + "?" + urllib.parse.urlencode({
        "client_id": cfg.ig_client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "state": str(int(time.time())),
    })


def _load(work_dir) -> dict:
    p = _token_path(work_dir)
    if not p.exists():
        return {}
    try:
        # utf-8-sig: a hand-edited token file from Notepad carries a BOM
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _save(work_dir, tok: dict) -> dict:
    p = _token_path(work_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(tok, indent=1), encoding="utf-8")
    return tok


def _form(url: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(payload).encode(),
                                 headers={"Content-Type":
                                          "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise InstagramError(f"Instagram refused the token request: "
                             f"{exc.read().decode('utf-8', 'replace')[:200]}") from exc


def _get(url: str, params: dict) -> dict:
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params))
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise InstagramError(_api_error(exc)) from exc


def _post_form(url: str, params: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode())
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise InstagramError(_api_error(exc)) from exc


def _api_error(exc: urllib.error.HTTPError) -> str:
    raw = exc.read().decode("utf-8", "replace")
    try:
        err = (json.loads(raw) or {}).get("error") or {}
    except Exception:
        err = {}
    msg, code, sub = err.get("message", raw[:200]), str(err.get("code", "")), err.get("error_subcode")
    low = msg.lower()
    if "professional" in low or "not a business" in low or "personal account" in low:
        return ("Instagram can only be posted to from a professional account — switch "
                "to Business or Creator in the app (Settings → Account type).")
    if "permission" in low or "permission" in low or code in ("10", "190", "200"):
        return (f"Instagram refused (the token is missing a permission or has expired): "
                f"{msg[:180]}")
    if "publish" in low and ("limit" in low or "rate" in low):
        return "Instagram's API posting limit for this account is used up today. " + msg[:160]
    if "resumable" in low or "upload_type" in low:
        return ("this app cannot use the direct (resumable) upload — it needs Facebook "
                "Login for Business. Set CLIPSMITH_IG_PUBLIC_BASE to the public URL your "
                "clips are reachable on instead.")
    return f"Instagram error {code or exc.code}" + (f"/{sub}" if sub else "") + f": {msg[:200]}"


def exchange(code: str, cfg, redirect_uri: str, work_dir) -> dict:
    """Code → 1-hour token → 60-day token, then remember the account id."""
    tok = _form(IG_TOKEN, {"client_id": cfg.ig_client_id, "client_secret": cfg.ig_client_secret,
                           "grant_type": "authorization_code", "redirect_uri": redirect_uri,
                           "code": code})
    short = tok.get("access_token")
    if not short:
        raise InstagramError(f"Instagram did not return a token: {str(tok)[:200]}")
    long = _get(f"{IG_GRAPH}/access_token",
                {"grant_type": "ig_exchange_token", "client_secret": cfg.ig_client_secret,
                 "access_token": short})
    tok = long if long.get("access_token") else tok
    tok["expires_at"] = time.time() + float(tok.get("expires_in", 60 * 86400)) - 3600
    tok["redirect_uri"] = redirect_uri
    try:
        me = _get(f"{IG_GRAPH}/me", {"fields": "id,username,account_type",
                                     "access_token": tok["access_token"]})
        tok["ig_user_id"] = me.get("id", "")
        tok["username"] = me.get("username", "")
        tok["account_type"] = me.get("account_type", "")
    except InstagramError:
        pass
    return _save(work_dir, tok)


def access_token(cfg, work_dir) -> str:
    """60-day token; refresh works once it is at least a day old and gives 60 more."""
    tok = _load(work_dir)
    if not tok.get("access_token"):
        raise InstagramError("not connected to Instagram yet")
    if tok.get("expires_at", 0) > time.time():
        return tok["access_token"]
    try:
        new = _get(f"{IG_GRAPH}/refresh_access_token",
                   {"grant_type": "ig_refresh_token", "access_token": tok["access_token"]})
    except InstagramError as exc:
        raise InstagramError("the Instagram connection expired — connect again "
                             f"({exc})") from exc
    if not new.get("access_token"):
        raise InstagramError("the Instagram connection expired — connect again")
    tok["access_token"] = new["access_token"]
    tok["expires_at"] = time.time() + float(new.get("expires_in", 60 * 86400)) - 3600
    _save(work_dir, tok)
    return tok["access_token"]


def connect_state(cfg, work_dir) -> dict:
    tok = _load(work_dir)
    on = bool(tok.get("access_token"))
    return {"configured": configured(cfg), "connected": on,
            "username": tok.get("username", ""), "ig_user_id": tok.get("ig_user_id", ""),
            "account_type": tok.get("account_type", ""), "expires_at": tok.get("expires_at"),
            "note": "" if configured(cfg) else
                    "set CLIPSMITH_IG_CLIENT_ID / _SECRET in .env to enable posting"}


def _ig_id(cfg, work_dir) -> str:
    override = str(getattr(cfg, "ig_user_id", "") or "").strip()
    if override:
        return override
    tok = _load(work_dir)
    if tok.get("ig_user_id"):
        return tok["ig_user_id"]
    me = _get(f"{IG_GRAPH}/me", {"fields": "id,username,account_type",
                                 "access_token": access_token(cfg, work_dir)})
    _save(work_dir, {**tok, "ig_user_id": me.get("id", ""),
                     "username": me.get("username", ""),
                     "account_type": me.get("account_type", "")})
    return me.get("id", "")


def _container(cfg, work_dir, params: dict) -> dict:
    ig = _ig_id(cfg, work_dir)
    if not ig:
        raise InstagramError("no Instagram account id — connect again")
    return _post_form(f"{GRAPH}/{ig}/media",
                      {**params, "access_token": access_token(cfg, work_dir)})


def _wait_container(cfg, work_dir, cid: str, tries: int = 40) -> str:
    """IN_PROGRESS → FINISHED (ready) / ERROR / EXPIRED. Publishing before FINISHED
    is the classic reason a post silently never appears."""
    status = "IN_PROGRESS"
    for _ in range(tries):
        d = _get(f"{GRAPH}/{cid}", {"fields": "status_code",
                                    "access_token": access_token(cfg, work_dir)})
        status = d.get("status_code", status)
        if status in ("FINISHED", "ERROR", "EXPIRED", "PUBLISHED"):
            break
        time.sleep(3)
    if status == "ERROR":
        raise InstagramError("Instagram could not ingest the video (container ERROR) — "
                             "usually the file is too big, too long, or the URL is not public")
    if status == "EXPIRED":
        raise InstagramError("the upload container expired before it was published")
    if status not in ("FINISHED", "PUBLISHED"):
        # publishing an unready container is the classic "it returned an id but the
        # Reel never appeared" failure, so stop and say so instead
        raise InstagramError(f"Instagram never finished processing the video (still "
                             f"{status} after ~{tries * 3}s) — usually the file is too "
                             f"big or longer than 15 minutes")
    return status


def post(path: str | Path, caption: str = "", cfg=None, work_dir="work",
         poll: bool = True) -> dict:
    """Publish one finished clip as a Reel. Returns {id, permalink, status, note}."""
    src = Path(path)
    if not src.exists():
        raise InstagramError(f"no such file: {src}")
    if not configured(cfg):
        raise InstagramError("no OAuth app configured")
    size = src.stat().st_size
    if size > MAX_BYTES:
        raise InstagramError(f"Instagram caps a Reel at 300 MB — this file is {size // 1048576} MB")

    note = ""
    mode = (getattr(cfg, "ig_upload", "auto") or "auto").strip().lower()
    base = str(getattr(cfg, "ig_public_base", "") or "").strip()
    params = {"caption": caption[:2200], "media_type": "REELS"}
    if getattr(cfg, "ig_share_feed", True):
        params["share_to_feed"] = "true"
    if getattr(cfg, "ig_ai_label", False):
        params["is_ai_generated"] = "true"

    cid = None
    if mode in ("auto", "resumable"):
        try:
            cid = _upload_resumable(cfg, work_dir, src, params)
        except InstagramError as exc:
            if mode == "resumable" or not base:
                raise
            note = f"direct upload unavailable ({str(exc)[:120]}) — used the public URL instead. "
    if cid is None:
        if not base:
            raise InstagramError(
                "Instagram needs the video on a public URL unless the app supports the "
                "direct (resumable) upload — set CLIPSMITH_IG_PUBLIC_BASE=https://your-host/clips/")
        cid = _container(cfg, work_dir, {**params,
                                         "video_url": base.rstrip("/") + "/" + src.name}).get("id", "")
    if not cid:
        raise InstagramError("Instagram did not create the media container")

    if poll:
        _wait_container(cfg, work_dir, cid)
    out = _post_form(f"{GRAPH}/{_ig_id(cfg, work_dir)}/media_publish",
                     {"creation_id": cid, "access_token": access_token(cfg, work_dir)})
    media_id = out.get("id", "")
    link = ""
    if media_id:
        try:
            link = _get(f"{GRAPH}/{media_id}",
                        {"fields": "permalink",
                         "access_token": access_token(cfg, work_dir)}).get("permalink", "")
        except InstagramError:
            link = ""
        # always hand back something clickable, even when the permalink lookup fails
        link = link or f"https://www.instagram.com/reel/{media_id}/"
    return {"id": media_id, "permalink": link, "container": cid,
            "status": "PUBLISHED", "note": note.strip()}


def _upload_resumable(cfg, work_dir, src: Path, params: dict) -> str:
    """The no-web-server path: create the container, then stream the bytes to
    rupload.facebook.com. Only apps on Facebook Login for Business get this."""
    cont = _container(cfg, work_dir, {**params, "upload_type": "resumable"})
    cid = cont.get("id", "")
    if not cid:
        raise InstagramError("Instagram did not return a resumable container id")
    blob = src.read_bytes()
    offset = 0
    while offset < len(blob):
        req = urllib.request.Request(f"{RUPLOAD}/{cid}", data=blob[offset:], method="POST",
                                     headers={"Authorization": "OAuth " + access_token(cfg, work_dir),
                                              "offset": str(offset),
                                              "file_size": str(len(blob))})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                body = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise InstagramError(_api_error(exc)) from exc
        try:
            got = int(json.loads(body or "{}").get("offset", len(blob)))
        except Exception:
            got = len(blob)
        if got <= offset:                       # no progress — stop instead of looping
            raise InstagramError("the direct upload made no progress")
        offset = got
    return cid
