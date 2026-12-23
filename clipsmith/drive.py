"""A Google Drive folder as ClipSmith's inbox.

Why this exists: a 2 GB recording cannot be mailed from the Mac to the PC, and
the ClipSmith server listens on 127.0.0.1 only, so there is no share path
between the two machines at all. Drive is the drop zone — upload from the Mac
(or a phone, or anywhere), and ClipSmith pulls the file down on the PC.

It runs on the *same* OAuth client that already uploads to YouTube, so there is
no second set of keys to paste: Google just grants one more scope to a
connection you already made.

Only ``drive.readonly`` is asked for. ClipSmith can list the folder and
download a file from it; it cannot delete, move, rename or overwrite anything
in the Drive, which is worth having straight in writing given what it is
pointed at.

Stdlib only, like the rest of the connectors here.
"""

from __future__ import annotations

import json
import logging
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

log = logging.getLogger("clipsmith.drive")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
SCOPES = "https://www.googleapis.com/auth/drive.readonly"

# what ClipSmith can actually read once the file is local (ffmpeg decides in the
# end — this only decides what is worth offering in the list)
_READABLE = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".ts", ".mpg", ".mpeg", ".avi",
             ".wmv", ".flv", ".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus"}

# people zip things to move them, so an archive in the inbox deserves better than
# "not readable" — it needs saying that Drive carries the loose file fine
_ARCHIVES = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"}


class DriveError(RuntimeError):
    pass


def configured(cfg) -> bool:
    """Drive rides on the YouTube OAuth client — one Google app, two scopes."""
    return bool(getattr(cfg, "yt_client_id", "") and getattr(cfg, "yt_client_secret", ""))


# ------------------------------------------------------------------- the token

def _path(work_dir: str | Path) -> Path:
    return Path(work_dir) / "drive.json"


def _load(work_dir: str | Path) -> dict:
    p = _path(work_dir)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _save(work_dir: str | Path, tok: dict) -> dict:
    p = _path(work_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(tok, indent=1), encoding="utf-8")
    return tok


def _post(url: str, payload: dict) -> dict:
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise DriveError(f"Google refused: {exc.read().decode('utf-8', 'replace')[:200]}") from exc


def auth_url(cfg, redirect_uri: str) -> str:
    if not configured(cfg):
        raise DriveError("no OAuth client configured — Drive reuses CLIPSMITH_YT_CLIENT_ID "
                         "and CLIPSMITH_YT_CLIENT_SECRET from .env")
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": cfg.yt_client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": "drive",
    })


def exchange(code: str, cfg, redirect_uri: str, work_dir: str | Path) -> dict:
    tok = _post(TOKEN_URL, {
        "code": code, "client_id": cfg.yt_client_id, "client_secret": cfg.yt_client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code"})
    if "access_token" not in tok:
        raise DriveError(f"Google did not return a token: {tok}")
    tok["expires_at"] = time.time() + float(tok.get("expires_in", 3600)) - 60
    tok["folder"] = _load(work_dir).get("folder", "")       # a re-connect keeps the folder
    try:
        tok["user"] = _about(cfg, work_dir, tok["access_token"])
    except DriveError:
        tok["user"] = ""
    log.info("Drive connected (%s), folder %r", tok.get("user") or "unknown user",
             tok.get("folder", ""))
    return _save(work_dir, tok)


def forget(work_dir: str | Path) -> dict:
    """Let the connection go. The folder choice is kept so reconnecting is one click."""
    tok = _load(work_dir)
    return _save(work_dir, {"folder": tok.get("folder", "")})


def access_token(cfg, work_dir: str | Path) -> str:
    tok = _load(work_dir)
    if not tok.get("refresh_token"):
        raise DriveError("not connected to Google Drive yet")
    if tok.get("expires_at", 0) > time.time():
        return tok["access_token"]
    try:
        new = _post(TOKEN_URL, {"client_id": cfg.yt_client_id,
                                "client_secret": cfg.yt_client_secret,
                                "grant_type": "refresh_token",
                                "refresh_token": tok["refresh_token"]})
    except DriveError as exc:
        raise DriveError("the Drive connection expired — connect it again "
                         f"({exc})") from exc
    new["expires_at"] = time.time() + float(new.get("expires_in", 3600)) - 60
    new["refresh_token"] = tok["refresh_token"]
    new["folder"] = tok.get("folder", "")
    new["user"] = tok.get("user", "")
    _save(work_dir, new)
    return new["access_token"]


def _about(cfg, work_dir, access: str) -> str:
    """Whose Drive this is, for the status chip. Never throws."""
    try:
        req = urllib.request.Request(f"{API}/about?fields=user(displayName,emailAddress)",
                                     headers={"Authorization": "Bearer " + access})
        with urllib.request.urlopen(req, timeout=20) as r:
            u = (json.loads(r.read().decode("utf-8", "replace")) or {}).get("user") or {}
        return u.get("displayName") or (u.get("emailAddress") or "").split("@")[0]
    except Exception as exc:                                # a dead lookup must not hide a good token
        log.debug("Drive about failed: %s", exc)
        return ""


# ------------------------------------------------------------------ the folder

_ID = re.compile(r"^[A-Za-z0-9_-]{10,}$")   # what a real Drive id looks like


def folder_id(link: str) -> str:
    """Pull the id out of anything they paste: a folders/ link, a ?id= link, or
    the bare id.

    The ``_ID`` check is the point of this function, not decoration: matching on
    the path word alone made ``/drive/folders/<id>`` hand back the literal string
    ``folders``, and requiring the base64url shape is also what stops a stray
    paste from becoming a folder id.
    """
    link = (link or "").strip()
    if not link:
        return ""
    m = urllib.parse.urlparse(link)
    if m.query:
        got = urllib.parse.parse_qs(m.query).get("id")
        if got and _ID.match(got[0]):
            return got[0]
    bits = [b for b in re.split(r"[/?#=&]+", urllib.parse.unquote(link)) if b]
    for i, b in enumerate(bits):
        if b.lower() in ("folders", "folder", "folders-view") and i + 1 < len(bits) \
                and _ID.match(bits[i + 1]):
            return bits[i + 1]
    return bits[-1] if len(bits) == 1 and _ID.match(bits[-1]) else ""


def set_folder(work_dir: str | Path, link_or_id: str) -> str:
    fid = folder_id(link_or_id)
    tok = _load(work_dir)
    tok["folder"] = fid
    _save(work_dir, tok)
    return fid


def get_folder(work_dir: str | Path) -> str:
    return _load(work_dir).get("folder", "")


def _api(path: str, cfg, work_dir, params: dict | None = None) -> dict:
    params = dict(params or {})
    url = f"{API}/{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + access_token(cfg, work_dir)})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            msg = json.loads(raw)["error"]["message"]
        except Exception:
            msg = raw[:200]
        if exc.code == 404:
            raise DriveError("that folder is not in this Drive — check the link, or it "
                             "belongs to a different Google account") from exc
        if exc.code == 403 and "Insufficient" in msg:
            raise DriveError("ClipSmith was connected before the Drive scope existed — "
                             "click Connect Drive again to grant it") from exc
        raise DriveError(msg) from exc


def folder_title(cfg, work_dir, fid: str) -> str:
    try:
        return _api(f"files/{fid}", cfg, work_dir, {"fields": "name,mimeType"}).get("name", "")
    except DriveError:
        return ""


def list_folders(cfg, work_dir) -> list[dict]:
    """Every folder in the Drive, so the inbox can be picked by name instead of
    copying a link on the other machine. Folder names and ids only — this never
    looks inside a folder, and it stops after a few pages either way."""
    rows, token, pages = [], "", 0
    while pages < 5:
        params = {
            "q": "mimeType = 'application/vnd.google-apps.folder' and trashed = false",
            "fields": "nextPageToken,files(id,name,parents,modifiedTime)",
            "orderBy": "modifiedTime desc", "pageSize": 100,
            "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
        if token:
            params["pageToken"] = token
        out = _api("files", cfg, work_dir, params)
        rows += out.get("files") or []
        token, pages = out.get("nextPageToken") or "", pages + 1
        if not token:
            break

    names = {f["id"]: f.get("name", "") for f in rows}
    parent = {f["id"]: (f.get("parents") or ["My Drive"])[0] for f in rows}

    def trail(fid: str) -> str:
        bits = []
        for _ in range(5):                      # five levels is plenty to recognise one
            pid = parent.get(fid, "My Drive")
            nm = names.get(pid) or "My Drive"
            bits.append(nm)
            if nm == "My Drive":
                break
            fid = pid
        return " / ".join(reversed(bits))

    return [{"id": f["id"], "name": f.get("name", ""), "where": trail(f["id"]),
             "modified": f.get("modifiedTime", "")} for f in rows]


def list_files(cfg, work_dir, fid: str = "") -> list[dict]:
    """What is sitting in the inbox folder, newest first."""
    fid = fid or get_folder(work_dir)
    if not fid:
        raise DriveError("no folder chosen yet — paste a Drive folder link first")
    out = _api("files", cfg, work_dir, {
        "q": f"'{fid}' in parents and trashed = false",
        "fields": "files(id,name,size,mimeType,modifiedTime,md5Checksum)",
        "orderBy": "modifiedTime desc",
        "pageSize": 60,
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    })
    rows = []
    for f in out.get("files") or []:
        ext = Path(f.get("name", "")).suffix.lower()
        native = (f.get("mimeType") or "").startswith("application/vnd.google.")
        readable = ext in _READABLE or ext == ""
        if native:
            why = "Google-native file — open it in Drive and download a copy as MP4"
        elif ext in _ARCHIVES:
            why = ("an archive — open it to pick a video inside" if ext == ".zip"
                   else "an archive ClipSmith cannot read inside — drop the video in loose")
        elif not readable:
            why = "not a video or audio ClipSmith can read"
        else:
            why = ""
        rows.append({
            "id": f["id"],
            "name": f.get("name", ""),
            "size": int(f.get("size") or 0),
            "modified": f.get("modifiedTime", ""),
            "ok": readable and not native,
            "zip": ext == ".zip" and not native,
            "why": why,
        })
    return rows


def download(cfg, work_dir, file_id: str, dest: Path, progress=None) -> Path:
    """Stream one file to disk. ``progress(bytes_done, total)`` is called as it goes."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{API}/files/{file_id}?alt=media&supportsAllDrives=true"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + access_token(cfg, work_dir)})
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp, "wb") as fh:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
    except urllib.error.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise DriveError(f"could not download it: {exc.read().decode('utf-8', 'replace')[:160]}") from exc
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    if not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise DriveError("Drive returned an empty file")
    tmp.replace(dest)
    log.info("Drive download finished: %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
    return dest


# --------------------------------------------------- reaching inside an archive

_ZIP_TAIL = 1 << 18          # 256 KiB holds the index of any ordinary archive

# zip64: an archive over 4 GiB (or with very large members) writes 8-byte sizes and
# offsets in a zip64 end-of-central-directory record, pointed to by a 20-byte locator
# just above the ordinary EOCD, plus a per-member extra field for the sentinels.
_Z64_LOC = b"PK\x06\x07"
_Z64_EOCD = b"PK\x06\x06"
_Z64_EXTRA = 0x0001


def _range(cfg, work_dir, file_id: str, start: int, end: int) -> bytes:
    """One byte range of a file's contents, not the whole file."""
    url = f"{API}/files/{file_id}?alt=media&supportsAllDrives=true"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + access_token(cfg, work_dir),
                                               "Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        if r.status != 206:
            raise DriveError("Drive would not send part of that file")
        return r.read()


def _z64_extra(buf, p: int, elen: int, usize: int, csize: int, loff: int):
    """The 32-bit sentinels of one central-directory entry, replaced by the 8-byte
    values the entry's zip64 extra field carries. The field lists only the values
    whose 32-bit twin was a sentinel, in a fixed order."""
    need = (usize == 0xFFFFFFFF, csize == 0xFFFFFFFF, loff == 0xFFFFFFFF)
    end, p = p + elen, p
    while p + 4 <= end:
        hid, sz = struct.unpack_from("<HH", buf, p)
        p += 4
        if hid == _Z64_EXTRA:
            q = p
            if need[0]:
                usize, = struct.unpack_from("<Q", buf, q); q += 8
            if need[1]:
                csize, = struct.unpack_from("<Q", buf, q); q += 8
            if need[2]:
                loff, = struct.unpack_from("<Q", buf, q); q += 8
            break
        p += sz
    return usize, csize, loff


def zip_index(cfg, work_dir, file_id: str, size: int) -> list[dict]:
    """The file table of a zip, read from the end of the file only.

    A zip keeps its central directory — every member's name, size and offset — in
    the last few kilobytes, so listing what is inside a 1 GB archive costs one
    256 KB range request instead of the whole download. That is what makes
    clipping out of a zipped episode worth doing at all. Archives over 4 GiB are
    zip64: the same read, but the counts and offsets come from the zip64
    end-of-central-directory record the tail points at.
    """
    if size <= 0:
        raise DriveError("that file has no size, so there is nothing to read")
    tail_len = min(_ZIP_TAIL, size)
    tail = eocd = -1
    for _ in range(3):
        tail = _range(cfg, work_dir, file_id, size - tail_len, size - 1)
        eocd = tail.rfind(b"PK\x05\x06")
        if eocd >= 0:
            break
        tail_len = min(tail_len * 8, size)          # an index bigger than one tail
    if eocd < 0:
        raise DriveError("no zip index at the end of that file")

    count = struct.unpack_from("<H", tail, eocd + 10)[0]
    cd_off = struct.unpack_from("<I", tail, eocd + 16)[0]
    # A zip64 archive writes 0xFFFF/0xFFFFFFFF here and puts the real numbers in a
    # record the 20-byte locator above the EOCD points to.
    if count == 0xFFFF or cd_off == 0xFFFFFFFF:
        li = tail.rfind(_Z64_LOC, 0, eocd)
        z64 = struct.unpack_from("<Q", tail, li + 8)[0] if li >= 0 else 0
        if not z64:
            raise DriveError("that archive is a zip64 one with no index locator — "
                             "re-save it as a plain zip, or drop the videos in loose")
        at = z64 - (size - tail_len)
        rec = tail[at:at + 56] if 0 <= at else \
            _range(cfg, work_dir, file_id, z64, z64 + 55)
        if rec[:4] != _Z64_EOCD:
            raise DriveError("that archive's zip64 index is not where it says it is")
        count, = struct.unpack_from("<Q", rec, 32)
        cd_off, = struct.unpack_from("<Q", rec, 48)

    # The directory sits between its offset and the EOCD; reach for it in one range
    # when the tail alone does not hold it.
    eocd_abs = size - tail_len + eocd
    cd_size = eocd_abs - cd_off
    start = cd_off - (size - tail_len)
    if start >= 0 and start + 46 <= len(tail):
        buf, at = tail, start
    elif cd_size > 0:
        buf, at = _range(cfg, work_dir, file_id, cd_off, cd_off + cd_size - 1), 0
    else:
        raise DriveError("that archive's index is too large to read")

    out, p = [], at
    while p + 46 <= len(buf) and buf[p:p + 4] == b"PK\x01\x02" and len(out) < count:
        flag, method = struct.unpack_from("<HH", buf, p + 8)
        csize, usize = struct.unpack_from("<II", buf, p + 20)
        nlen, elen, clen = struct.unpack_from("<HHH", buf, p + 28)
        loff = struct.unpack_from("<I", buf, p + 42)[0]
        if usize == 0xFFFFFFFF or csize == 0xFFFFFFFF or loff == 0xFFFFFFFF:
            usize, csize, loff = _z64_extra(buf, p + 46 + nlen, elen, usize, csize, loff)
        name = buf[p + 46:p + 46 + nlen].decode("utf-8", "replace")
        if flag & 1:
            why, ok = "that archive is password protected", False
        elif name.endswith("/"):
            why, ok = "", False
        elif method not in (0, 8):
            why, ok = "packed in a way ClipSmith cannot unpack", False
        elif Path(name).suffix.lower() not in _READABLE:
            why, ok = "not a video or audio ClipSmith can read", False
        else:
            why, ok = "", True
        out.append({"name": name, "base": Path(name).name, "size": usize, "csize": csize,
                    "offset": loff, "method": method, "ok": ok, "why": why})
        p += 46 + nlen + elen + clen
    return [m for m in out if not m["name"].endswith("/")]


def zip_extract(cfg, work_dir, file_id: str, size: int, member: str, dest: Path,
                progress=None) -> Path:
    """Pull one member out of a zip by fetching only that member's own bytes.

    The member's name is treated as data, never as a path: the file lands where
    the caller said it lands. Nothing in the archive is run, and the byte count
    is checked against what the index promised before anything is renamed.
    """
    row = next((m for m in zip_index(cfg, work_dir, file_id, size) if m["name"] == member), None)
    if not row:
        raise DriveError("that file is not in the archive")
    if not row["ok"]:
        raise DriveError(row["why"] or "cannot read that file out of the archive")

    hdr = _range(cfg, work_dir, file_id, row["offset"], row["offset"] + 63)
    if hdr[:4] != b"PK\x03\x04":
        raise DriveError("the archive's internal layout is not something ClipSmith can read")
    nlen, elen = struct.unpack_from("<HH", hdr, 26)
    first = row["offset"] + 30 + nlen + elen

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    url = f"{API}/files/{file_id}?alt=media&supportsAllDrives=true"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + access_token(cfg, work_dir),
                                               "Range": f"bytes={first}-{first + row['csize'] - 1}"})
    dec = zlib.decompressobj(-zlib.MAX_WBITS) if row["method"] == 8 else None
    got = 0
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            if r.status != 206:
                raise DriveError("Drive would not send part of that file")
            with open(tmp, "wb") as fh:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(dec.decompress(chunk) if dec else chunk)
                    got += len(chunk)
                    if progress:
                        progress(got, row["csize"])
                if dec:
                    fh.write(dec.flush())
        have = tmp.stat().st_size if tmp.exists() else 0
        if have != row["size"]:
            raise DriveError(f"the archive promised {row['size']:,} bytes and gave {have:,}")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    log.info("pulled %r out of the archive → %s (%.1f MB)", member, dest.name, dest.stat().st_size / 1e6)
    return dest


def status(cfg, work_dir) -> dict:
    tok = _load(work_dir)
    out = {"configured": configured(cfg), "connected": bool(tok.get("refresh_token")),
           "user": tok.get("user", ""), "folder": tok.get("folder", "")}
    if out["connected"] and out["folder"]:
        out["folder_name"] = folder_title(cfg, work_dir, out["folder"])
    return out
