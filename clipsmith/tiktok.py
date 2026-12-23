"""Post finished clips to your own TikTok with the official Content Posting API.

Stdlib only (urllib + json + hashlib) — nothing extra to install.

One-time setup, all on TikTok's side (see README → "Posting to TikTok"): you
register an app on the TikTok for Developers portal, enable the Content Posting
API on it, add ``http://127.0.0.1:8080/oauth/tiktok`` as the redirect URI, and
put the client key + secret in ``.env``. ClipSmith then runs the consent dance in
your browser and keeps the tokens in ``work/tiktok.json``.

What this API can and cannot do — read this before expecting public posts:
* the video bytes go straight from this machine to TikTok (``FILE_UPLOAD``), so
  no web server, no public URL, nothing to tunnel
* **until TikTok audits the app, every post is forced to ``SELF_ONLY`` (private)
  and at most 5 accounts may post per 24 h** — that is a server-side rule, not a
  ClipSmith setting, and the error says so if you ask for anything else. Their
  Content Sharing Guidelines put it as: "Unaudited API Clients can only post
  contents in SELF_ONLY viewership", and to lift it "your API client must undergo
  an audit"
* the audit needs a public URL you own + a demo video of the whole flow, and its
  guidelines say the app should serve a wide audience, so a personal uploader is
  a gray area — the draft flow below is the honest fallback
* drafts (the default, ``CLIPSMITH_TT_MODE=draft``) land in the app's TikTok inbox
  instead: you finish them in the phone app, where *you* pick the audience, so the
  post goes out public. 5 pending drafts max per 24 h
* posting privately and flipping the audience afterwards is not a good substitute:
  this API has no edit/privacy/delete endpoint, so the flip is a manual job in the
  app anyway, and the clip spends its first hours sitting unlisted. Draft beats it
  for the same one tap
* TikTok caps a creator at roughly 15 API posts a day, shared across all apps
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("clipsmith.tiktok")

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
USER_URL = "https://open.tiktokapis.com/v2/user/info/"
API = "https://open.tiktokapis.com/v2/post/publish"
SCOPES = "video.publish,video.upload"
# TikTok: every chunk 5–64 MB (the last one may be smaller), file ≤ 4 GB / 10 min
CHUNK = 10 * 1024 * 1024
MAX_BYTES = 4 * 1024 * 1024 * 1024


class TikTokError(RuntimeError):
    pass


def _token_path(work_dir: str | Path) -> Path:
    return Path(work_dir) / "tiktok.json"


def configured(cfg) -> bool:
    return bool(getattr(cfg, "tt_client_key", "") and getattr(cfg, "tt_client_secret", ""))


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _quote_all(string, safe="", encoding=None, errors=None, **_):
    """urlencode() hands this the (value, safe, encoding, errors) it wants applied.
    Everything is percent-encoded, spaces as %20 — nothing left to misread."""
    return urllib.parse.quote(str(string), safe="")


CODE_TTL = 15 * 60          # a TikTok authorisation code is good for ~10 minutes


def _attempts(tok: dict) -> dict:
    """Consent links handed out and not yet finished, keyed by the ``state`` we sent.

    Keying by state is the whole point. With one global verifier — the obvious way
    to do this — clicking Connect twice, or leaving an older consent tab open while a
    newer one runs, overwrites the value the first tab still needs, and that tab dies
    on TikTok's ``Code verifier or code challenge is invalid`` with nothing on our
    side to explain it. Each tab then carries its own state, and the state picks the
    verifier that belongs to it."""
    raw = tok.get("pending")
    return dict(raw) if isinstance(raw, dict) else {}


def _keep_fresh(attempts: dict) -> dict:
    now = time.time()
    live = [(k, v) for k, v in attempts.items()
            if isinstance(v, dict) and now - float(v.get("ts", 0)) < CODE_TTL]
    return dict(sorted(live, key=lambda kv: float(kv[1]["ts"]))[-8:])


def auth_url(cfg, redirect_uri: str) -> str:
    """The consent link to open in the browser. PKCE is mandatory for desktop apps,
    so the verifier rides along inside the state we keep in the token file."""
    if not configured(cfg):
        raise TikTokError("no OAuth app configured — set CLIPSMITH_TT_CLIENT_KEY and "
                          "CLIPSMITH_TT_CLIENT_SECRET in .env")
    verifier = _b64url(secrets.token_bytes(48))
    # TikTok breaks PKCE right here. RFC 7636 defines S256 as
    # BASE64URL(SHA256(verifier)), but their Login Kit docs say "You must use hex
    # encoding of SHA256 to generate the code challenge from the code verifier", and
    # their sample is `CryptoJS.SHA256(code_verifier).toString(CryptoJS.enc.Hex)`.
    # The damage is quiet: the consent page accepts any string as the challenge and
    # stores it, so sign-in looks fine, and then the token call answers
    # "Code verifier or code challenge is invalid" every single time, because TikTok
    # hashes our verifier into 64 hex chars and compares that to the 43-char base64url
    # value we sent. 64 hex chars also sits inside the 43–128 length the docs allow.
    challenge = hashlib.sha256(verifier.encode()).hexdigest()
    state = _b64url(secrets.token_bytes(12))
    scope = ",".join((getattr(cfg, "tt_scopes", "") or SCOPES).replace(",", " ").split())
    # Merge, don't replace. This file also holds the access + refresh tokens, so
    # writing a fresh dict here quietly disconnects an account every time someone
    # merely asks for the consent link — which the UI does on each page load.
    tok = _load(work_dir_of(cfg))
    attempts = _keep_fresh(_attempts(tok))
    attempts[state] = {"verifier": verifier, "redirect_uri": redirect_uri, "ts": time.time()}
    tok.update({"pending": attempts, "pkce_verifier": verifier, "pkce_state": state,
                "redirect_uri": redirect_uri})
    _save(work_dir_of(cfg), tok)
    log.info("TikTok consent link out (state %s, %d in flight, scopes %s)",
             state, len(attempts), scope)
    return AUTH_URL + "?" + urllib.parse.urlencode({
        # TikTok names this parameter client_key on the authorize endpoint (the token
        # endpoint uses the same word). Sending it as client_id — the OAuth2 habit —
        # gets back error=param_error&error_type=client_key, which reads like a bad
        # key when the key was fine and only the label was wrong.
        "client_key": cfg.tt_client_key,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        # TikTok's authorize endpoint wants scopes comma-separated — its own docs say
        # "comma (,) separated string of authorization scope(s)". A space reads as one
        # unrecognised scope called "video.publish video.upload" and the consent page
        # answers with a bare "scope" error. Spaces in .env are accepted and converted.
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        # quote_plus (urlencode's default) writes the scope separator as "+", which
        # only means space if the server bothers to decode form-encoding in a query
        # string. TikTok's own redirects use %20, so send what they send.
    }, quote_via=_quote_all)


def work_dir_of(cfg) -> str | Path:
    return getattr(cfg, "work_dir", "work")


def _load(work_dir: str | Path) -> dict:
    p = _token_path(work_dir)
    if not p.exists():
        return {}
    try:
        # utf-8-sig: a hand-edited token file from Notepad carries a BOM
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _save(work_dir: str | Path, tok: dict) -> dict:
    p = _token_path(work_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(tok, indent=1), encoding="utf-8")
    return tok


def _post_token(cfg, payload: dict) -> dict:
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(TOKEN_URL, data=data, headers={
        "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise TikTokError(f"TikTok refused the token request: "
                          f"{exc.read().decode('utf-8', 'replace')[:200]}") from exc


def _get_user(cfg, access: str) -> dict:
    """Cosmetic lookup: which account is this? TikTok never returns the @handle —
    the closest thing is display_name — and it needs the user.info.basic scope."""
    url = USER_URL + "?" + urllib.parse.urlencode({"fields": "open_id,display_name,avatar_url"})
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + access})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:                    # never fail a connect over a name tag
        log.info("TikTok userinfo not available: %s", str(exc)[:120])
        return {}
    return (out.get("data") or {}).get("user") or {}


def _fill_name(cfg, work_dir: str | Path, tok: dict) -> dict:
    """Cache the account's display name in the token file, once, so the UI can say
    *which* TikTok is connected without asking TikTok on every page load."""
    if tok.get("creator_username") or not tok.get("access_token"):
        return tok
    if time.time() - float(tok.get("identity_at", 0)) < 600:
        return tok
    tok["identity_at"] = time.time()          # stamped even on a miss, so a dead
    name = _get_user(cfg, tok["access_token"]).get("display_name", "")   # lookup can't
    if name:                                  # be retried on every page load
        tok["creator_username"] = name
    return _save(work_dir, tok)


def exchange(code: str, cfg, redirect_uri: str, work_dir: str | Path,
             state: str = "") -> dict:
    """Swap the code TikTok sent back for tokens (access 24 h, refresh 365 days).

    ``state`` is what TikTok echoed back from the consent link, and it is what tells
    us which verifier this code belongs to."""
    prev = _load(work_dir)
    attempts = _attempts(prev)
    attempt = attempts.pop(state, None) if state else None
    if attempt is None:
        if not prev.get("pkce_verifier"):
            raise TikTokError("ClipSmith has no sign-in in progress to finish — open "
                              "ClipSmith and click Connect again")
        log.warning("TikTok callback state %r is not one of the %d links handed out; "
                    "falling back to the newest verifier", state, len(attempts))
        verifier, wanted = prev.get("pkce_verifier", ""), prev.get("redirect_uri", "")
    else:
        verifier, wanted = attempt.get("verifier", ""), attempt.get("redirect_uri", redirect_uri)
    log.info("TikTok token exchange: state %r, verifier %d chars, redirect %s",
             state or "(unknown)", len(verifier), wanted or redirect_uri)
    tok = _post_token(cfg, {
        "client_key": cfg.tt_client_key, "client_secret": cfg.tt_client_secret,
        "code": code, "grant_type": "authorization_code",
        "redirect_uri": wanted or redirect_uri,
        "code_verifier": verifier})
    if "access_token" not in tok:
        log.warning("TikTok refused the token: %s", str(tok)[:200])
        raise TikTokError(f"TikTok did not return a token: {tok}")
    tok["expires_at"] = time.time() + float(tok.get("expires_in", 86400)) - 120
    tok["redirect_uri"] = wanted or redirect_uri
    tok = _fill_name(cfg, work_dir, _save(work_dir, tok))
    log.info("connected to TikTok as %s (scopes: %s)",
             tok.get("creator_username") or tok.get("open_id", "?"), tok.get("scope", ""))
    return tok


def access_token(cfg, work_dir: str | Path) -> str:
    """TikTok tokens live 24 h; the refresh works without asking the user again,
    and it rotates, so the new one always replaces the old."""
    tok = _load(work_dir)
    if not tok or not tok.get("refresh_token"):
        raise TikTokError("not connected to TikTok yet")
    if tok.get("expires_at", 0) > time.time():
        return tok["access_token"]
    new = _post_token(cfg, {"client_key": cfg.tt_client_key,
                            "client_secret": cfg.tt_client_secret,
                            "grant_type": "refresh_token",
                            "refresh_token": tok["refresh_token"]})
    if "access_token" not in new:
        raise TikTokError("the TikTok connection expired — connect again")
    new["expires_at"] = time.time() + float(new.get("expires_in", 86400)) - 120
    new["refresh_token"] = new.get("refresh_token") or tok["refresh_token"]
    new["redirect_uri"] = tok.get("redirect_uri", "")
    _save(work_dir, new)
    return new["access_token"]


def _api(cfg, work_dir, path: str, body: dict | None = None) -> dict:
    # TikTok documents every endpoint with a trailing slash; drop it and the call only
    # works if the host happens to redirect a POST, which is not something to rely on
    req = urllib.request.Request(f"{API}/{path.strip('/')}/",
                                 data=json.dumps(body or {}).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + access_token(cfg, work_dir),
                                          "Content-Type": "application/json; charset=UTF-8"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            out = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise TikTokError(_api_error(exc)) from exc
    err = out.get("error") or {}
    if out.get("status_code") not in (0, None) or err.get("code"):
        raise TikTokError(_friendly(err.get("message") or str(out), err.get("code") or ""))
    return out.get("data") or {}


def _friendly(msg: str, code: str) -> str:
    low = f"{code} {msg}".lower()
    if "private" in low or "unaudited" in low:
        return ("TikTok only lets an unaudited app post to PRIVATE accounts "
                "(SELF_ONLY) — set CLIPSMITH_TT_PRIVACY=SELF_ONLY, or get the app "
                "audited for public posting. " + msg[:160])
    if "active_user_cap" in low or "too_many_posts" in low:
        return "TikTok posting cap reached for today (per-creator and per-app limits). " + msg[:160]
    if "spam" in low:
        return "TikTok flagged this post (spam_risk). Try again later. " + msg[:160]
    return f"TikTok error ({code or '?'}): {msg[:200]}"


def _api_error(exc: urllib.error.HTTPError) -> str:
    raw = exc.read().decode("utf-8", "replace")
    try:
        err = (json.loads(raw) or {}).get("error") or {}
        return _friendly(err.get("message") or raw[:200], err.get("code") or "")
    except Exception:
        return f"TikTok error {exc.code}: {raw[:200]}"


def creator_info(cfg, work_dir) -> dict:
    """What this account is actually allowed to post: privacy options, max length."""
    return _api(cfg, work_dir, "creator_info/query")


def forget(work_dir: str | Path) -> bool:
    """Drop the stored tokens — the switch-account button. Nothing is deleted from
    disk and no clip already sent is affected; it only clears the keys, so the next
    Connect starts from scratch and can land on a different TikTok account."""
    tok = _load(work_dir)
    if not (tok.get("access_token") or tok.get("refresh_token")):
        return False
    _save(work_dir, {})
    return True


def connect_state(cfg, work_dir: str | Path) -> dict:
    tok = _fill_name(cfg, work_dir, _load(work_dir))
    on = bool(tok.get("access_token") or tok.get("refresh_token"))
    key = (getattr(cfg, "tt_client_key", "") or "").strip()
    note = ""
    if not configured(cfg):
        note = "set CLIPSMITH_TT_CLIENT_KEY / _SECRET in .env to enable posting"
    elif key.startswith("sba"):
        # TikTok's sandbox keys start this way; the production one does not. Worth
        # saying out loud because a sandbox app authorises against its own list of
        # redirect URIs and its own Test accounts, so a sign-in that works there can
        # still fail with the production key and the other way round.
        note = ('this looks like a sandbox app key (it starts with "sba") — a sandbox app '
                "only signs in the accounts on its Test accounts list, and its redirect "
                "URIs are a separate list from the production app's")
    return {"configured": configured(cfg), "connected": on,
            "privacy": cfg_tt_privacy(cfg), "mode": getattr(cfg, "tt_mode", "direct"),
            # which app this page is talking to, enough to recognise it in the console
            "app": (key[:6] + "…") if key else "",
            # the handle if TikTok gave one (it needs the video.publish scope for it),
            # otherwise the bare open_id, which is a faceless 40-char string
            "user": tok.get("creator_username", ""),
            "open_id": tok.get("open_id", ""),
            "scopes": tok.get("scope", ""),
            "expires_at": tok.get("expires_at"),
            "note": note}


def cfg_tt_privacy(cfg) -> str:
    return getattr(cfg, "tt_privacy", "SELF_ONLY") or "SELF_ONLY"


def _pick_privacy(cfg, work_dir, wanted: str) -> tuple[str, str]:
    """Ask TikTok what this account may use; never send something it will reject."""
    try:
        allowed = creator_info(cfg, work_dir).get("list") or []
        names = [row.get("privacy_level") for row in allowed if row.get("privacy_level")]
    except TikTokError as exc:
        if "unaudited" in str(exc).lower() or "private" in str(exc).lower():
            names = ["SELF_ONLY"]
        else:
            raise
    if not names:
        names = ["SELF_ONLY"]
    if wanted in names:
        return wanted, ""
    fallback = "SELF_ONLY" if "SELF_ONLY" in names else names[0]
    return fallback, (f"TikTok will not let this account post as {wanted} — posting "
                      f"as {fallback} instead (allowed: {', '.join(names)})")


def post(path: str | Path, caption: str = "", cfg=None,
         work_dir: str | Path = "work", privacy: str | None = None,
         mode: str | None = None, poll: bool = True) -> dict:
    """Send one finished clip. Returns {publish_id, url, privacy, status, note}."""
    src = Path(path)
    if not src.exists():
        raise TikTokError(f"no such file: {src}")
    if not configured(cfg):
        raise TikTokError("no OAuth app configured")
    size = src.stat().st_size
    if size > MAX_BYTES:
        raise TikTokError("TikTok caps a post at 4 GB — this file is bigger")

    mode = (mode or getattr(cfg, "tt_mode", "direct") or "direct").strip().lower()
    privacy = privacy or cfg_tt_privacy(cfg)
    note = ""
    chunks = max(1, -(-size // CHUNK))
    chunk = -(-size // chunks)                      # even-ish, and the last one is smaller
    source = {"source": "FILE_UPLOAD", "video_size": size,
              "chunk_size": chunk, "total_chunk_count": chunks}
    if mode == "draft":
        # A draft carries no privacy level — you pick that in the app when you post it.
        # It still needs the bytes: an inbox entry with no video behind it is empty.
        privacy = "DRAFT"
        init = _api(cfg, work_dir, "inbox/video/init",
                    {"post_info": {"title": caption[:2200]}, "source_info": source})
    else:
        privacy, note = _pick_privacy(cfg, work_dir, privacy)
        init = _api(cfg, work_dir, "video/init", {
            "post_info": {
                "title": caption[:2200],
                "privacy_level": privacy,
                "disable_duet": False, "disable_comment": False, "disable_stitch": False,
                "video_cover_timestamp_ms": 1000,
                "brand_content_toggle": False, "brand_organic_toggle": False,
            },
            "source_info": source,
        })
    upload_url, publish_id = init.get("upload_url", ""), init.get("publish_id", "")
    if not upload_url:
        raise TikTokError("TikTok did not give an upload URL")
    _put_file(upload_url, src, size, chunk, chunks)

    out = {"publish_id": publish_id, "url": "", "privacy": privacy,
           "status": "PROCESSING_UPLOAD", "note": note}
    if poll:
        out.update(_wait(cfg, work_dir, publish_id))
    if mode == "draft":
        out["note"] = " ".join(x for x in (note, "sitting in your TikTok inbox — open the "
                                   "app to check the caption and hit Post") if x)
    return out


def _put_file(url: str, src: Path, size: int, chunk: int, total: int) -> None:
    """Sequential chunk PUTs straight to TikTok's upload host."""
    with open(src, "rb") as fh:
        for i in range(total):
            blob = fh.read(chunk)
            if not blob:
                break
            start = i * chunk
            req = urllib.request.Request(url, data=blob, method="PUT", headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {start}-{start + len(blob) - 1}/{size}",
                "chunk_size": str(len(blob)),
                "total_chunk_count": str(total),
                "chunk_index": str(i)})
            tries = 0
            while True:
                tries += 1
                try:
                    with urllib.request.urlopen(req, timeout=600) as r:
                        r.read()
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code in (429, 500, 502, 503, 504) and tries < 4:
                        time.sleep(2 * tries)
                        continue
                    raise TikTokError(f"chunk {i + 1}/{total} rejected: "
                                      f"{exc.read().decode('utf-8', 'replace')[:180]}") from exc
                except urllib.error.URLError as exc:
                    if tries >= 4:
                        raise TikTokError(f"upload dropped on chunk {i + 1}/{total}: {exc}") from exc
                    time.sleep(2 * tries)


def _wait(cfg, work_dir, publish_id: str, tries: int = 40) -> dict:
    """TikTok processes the video server-side; the status endpoint is the only way
    to learn whether it actually went out."""
    last = {"status": "PROCESSING_UPLOAD", "url": "", "fail_reason": ""}
    for _ in range(tries):
        data = _api(cfg, work_dir, "status/fetch", {"publish_id": publish_id})
        last = {"status": data.get("status", ""), "url": data.get("url", ""),
                "fail_reason": data.get("fail_reason", "")}
        if last["status"] in ("PUBLISH_COMPLETE", "FAILED", "SEND_TO_USER_INBOX"):
            return last
        time.sleep(3)
    return last
