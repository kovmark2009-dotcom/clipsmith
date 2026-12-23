"""Clip library: an index of every finished clip on disk.

Clips are rendered into ``work/`` and never deleted, but the live-session
registry that serves them (``server.LIVE``) lives in memory — close the server
and yesterday's live clips become invisible even though the files are right
there. The library fixes that by scanning the disk on demand: every rendered
clip under ``work/`` (live spikes and VOD runs), each row carrying the
metadata a UI card needs plus a stable work-dir-relative ``id`` used for
streaming, zipping and posting.

Read-only over the user's files: nothing here moves, rewrites or deletes.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .util import load_json, log

# a live session dir is "<channel>-<lid>" with lid = uuid4().hex[:10]
_SESSION_RE = re.compile(r"^(?P<ch>.+)-(?P<lid>[0-9a-f]{10})$")
# a job dir is "<YYYYMMDD>-<HHMMSS>-<slug>" (ingest.make_job)
_JOB_TS_RE = re.compile(r"^(\d{8})-(\d{6})-")
# the Drive-inbox recording convention: <creator>_<hh-mm-ss>_<id>_<category>
_DRIVE_RE = re.compile(r"^([A-Za-z0-9]+)[_-]\d{2}[-_]\d{2}[-_]\d{2}[_-]\d{4}[_-]")


def safe_path(work_dir: Path, rel: str) -> Path:
    """Resolve a library id (work-dir-relative clip path) to a real file.

    Raises ``ValueError`` on anything that is not a plain ``.mp4`` inside
    ``work_dir`` — absolute paths, drive letters, ``..``, symlinks out — so a
    caller can map the failure to a 400 without any risky filesystem access."""
    rel = (rel or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise ValueError("Bad clip path")
    parts = rel.split("/")
    if any(p == ".." or p == "" for p in parts):
        raise ValueError("Bad clip path")
    root = Path(work_dir).resolve()
    p = (root / rel).resolve()
    try:
        p.relative_to(root)
    except ValueError:
        raise ValueError("Clip path escapes the work directory")
    if p.suffix.lower() != ".mp4" or not p.is_file():
        raise ValueError("No such clip")
    return p


def _date_of(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _ts_from_dirname(name: str) -> float | None:
    m = _JOB_TS_RE.match(name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").timestamp()
    except ValueError:
        return None


def _load_meta(path: Path) -> dict:
    """A small JSON sidecar (session.json / source.json); {} when absent or bad."""
    try:
        if path.exists():
            d = load_json(path)
            return d if isinstance(d, dict) else {}
    except Exception:
        pass
    return {}


def _creator_from_source(src: str) -> str:
    """Best-effort creator label for a VOD run: the Drive-inbox filename
    convention when it matches, else the source itself (a URL is its own
    honest label — ClipSmith never invents a channel name it cannot see)."""
    s = str(src or "").strip()
    if not s:
        return ""
    if s.lower().startswith(("http://", "https://")):
        return s
    stem = Path(s).stem
    m = _DRIVE_RE.match(stem)
    return m.group(1) if m else stem


def _live_rows(sess: Path, work_dir: Path) -> list[dict]:
    """Every finished clip of one live session, keyed to the session's channel
    and start time. Old sessions have no session.json: the channel comes out of
    the folder name and the date from the spikes file or the folder itself."""
    meta = _load_meta(sess / "session.json")
    channel = str(meta.get("channel") or "").strip()
    if not channel:
        m = _SESSION_RE.match(sess.name)
        channel = m.group("ch") if m else sess.name
    ts = meta.get("started")
    if not isinstance(ts, (int, float)):
        try:
            sp = sess / "spikes.json"
            ts = sp.stat().st_mtime if sp.exists() else sess.stat().st_ctime
        except OSError:
            ts = sess.stat().st_mtime
    rows: list[dict] = []
    spikes_dir = sess / "spikes"
    if not spikes_dir.is_dir():
        return rows
    for spike in sorted(spikes_dir.iterdir()):
        cj = spike / "clips.json"
        if not spike.is_dir() or not cj.exists():
            continue
        data = _load_meta(cj)          # {} on a corrupt file — spike is skipped
        if not data:
            continue
        for i, c in enumerate(data.get("clips") or []):
            fname = Path(str(c.get("file") or f"clip_{i + 1:02d}.mp4")).name
            f = spike / "clips" / fname
            if not f.exists():
                continue
            rows.append({
                "id": f.relative_to(work_dir).as_posix(),
                "kind": "live",
                "creator": channel,
                "live_id": sess.name,
                "session": sess.name,
                "ts": float(ts),
                "date": _date_of(float(ts)),
                "title": str(c.get("title") or ""),
                "hook": str(c.get("hook_text") or ""),
                "score": c.get("score"),
                "breakdown": c.get("breakdown"),
                "duration": round(float(c.get("end") or 0) - float(c.get("start") or 0), 1),
                "hashtags": c.get("hashtags") or [],
                "reason": str(c.get("reason") or ""),
                "source": f"#{channel} · live",
            })
    return rows


def _vod_rows(d: Path, work_dir: Path) -> list[dict]:
    """Every finished clip of one VOD/video run. The creator comes from the
    source.json a run now writes (yt-dlp's uploader/channel, or the input
    file's name); older runs fall back to the filename heuristic."""
    data = _load_meta(d / "clips.json")
    clips = data.get("clips") or []
    if not clips:
        return []
    src = str(data.get("source") or "")
    meta = _load_meta(d / "source.json")
    creator = (str(meta.get("channel") or meta.get("uploader") or meta.get("title") or "").strip()
               or _creator_from_source(src) or d.name)
    ts = _ts_from_dirname(d.name)
    if ts is None:
        try:
            ts = d.stat().st_ctime
        except OSError:
            ts = (d / "clips.json").stat().st_mtime
    rows: list[dict] = []
    for i, c in enumerate(clips):
        fname = Path(str(c.get("file") or f"clip_{i + 1:02d}.mp4")).name
        f = d / "clips" / fname
        if not f.exists():
            continue
        rows.append({
            "id": f.relative_to(work_dir).as_posix(),
            "kind": "vod",
            "creator": creator,
            "job_id": d.name,
            "ts": float(ts),
            "date": _date_of(float(ts)),
            "title": str(c.get("title") or ""),
            "hook": str(c.get("hook_text") or ""),
            "score": c.get("score"),
            "breakdown": c.get("breakdown"),
            "duration": round(float(c.get("end") or 0) - float(c.get("start") or 0), 1),
            "hashtags": c.get("hashtags") or [],
            "reason": str(c.get("reason") or ""),
            "source": src or creator,
        })
    return rows


def scan(work_dir: Path) -> list[dict]:
    """Every finished clip under ``work_dir``, newest first. One row per
    rendered mp4 that a clips.json describes and the file still exists for —
    half-finished runs and deleted files simply do not appear."""
    work_dir = Path(work_dir)
    rows: list[dict] = []
    live = work_dir / "live"
    if live.is_dir():
        for sess in live.iterdir():
            if not sess.is_dir() or sess.name.startswith("."):
                continue
            try:
                rows.extend(_live_rows(sess, work_dir))
            except Exception as exc:
                log.warning("library: live session %s unreadable (%s)",
                            sess.name, str(exc)[:120])
    for d in work_dir.iterdir():
        if not d.is_dir() or d.name.startswith(".") or d.name == "live":
            continue
        if not (d / "clips.json").exists():
            continue
        try:
            rows.extend(_vod_rows(d, work_dir))
        except Exception as exc:
            log.warning("library: job %s unreadable (%s)", d.name, str(exc)[:120])
    rows.sort(key=lambda r: (-r["ts"], r["id"]))
    return rows