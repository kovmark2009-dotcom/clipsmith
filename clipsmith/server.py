"""ClipSmith local web app — a FastAPI server driving the existing pipeline.

Serves the web UI (index.html + app.css + app.js + a self-hosted font) and a small JSON API:
  POST /api/upload            multipart file -> saved local path
  POST /api/jobs              start a pipeline run -> {job_id}
  GET  /api/jobs/{id}/progress  poll stage + percent
  GET  /api/jobs/{id}/result    finished clips (with playable URLs)
  GET  /api/jobs/{id}/clip/{f}  stream a rendered clip
  GET  /api/library             every finished clip on disk (live + VOD), sorted
  GET  /api/library/clip?id=…   stream one library clip by its work-dir-relative id
  GET  /api/library/zip         download a filtered set of library clips as one zip
  GET  /api/models            LM Studio model list for the picker
  POST /api/live/watch        watch a live channel's chat (+ record it, auto-clip)
  GET  /api/live/{id}/status  spikes, recorder state and the clips rendered so far
  GET  /api/live/{id}/clip/{n} / zip   the clips from that live session
  GET  /api/campaigns             ranked Content Rewards boards (gaming/streamers)
  GET  /api/campaigns/brief       one campaign's rates + rules
  POST /api/campaign/rules        requirement text -> the settings to run with
  GET  /api/youtube/status        are we connected to a channel?
  GET  /api/youtube/connect       the Google consent link (+ /oauth/youtube returns)
  POST /api/youtube/upload        push one finished clip to YouTube
  GET  /api/tiktok/status|connect · POST /api/tiktok/post|forget  (+ /oauth/tiktok)
  GET  /api/instagram/status|connect · POST /api/instagram/post (+ /oauth/instagram)
  GET  /api/drive/status|connect|files · POST /api/drive/folder|pull (+ /oauth/drive)
                                     ...a Drive folder as an upload inbox

By default this listens on 127.0.0.1 only. ``--tailnet`` opens it to your Tailscale
addresses so a phone can drive it; nothing else is reachable, and nothing leaves
your machine unless you connect an account and click a post button — that one call
goes to the platform, and only for the clip you chose.
"""

from __future__ import annotations

import hashlib
import ipaddress
import queue
import re
import shutil
import socket
import threading
import time
import uuid
import webbrowser
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from . import drive, eligibility, hooktext, instagram, library, liverec, tiktok, youtube
from . import campaigns as campaigns_mod
from .config import load_config
from .ingest import make_job
from .pipeline import run_pipeline
from .util import Job, fmt_clock, load_json, log, probe_video, run_ffmpeg, save_json, slugify

STATIC = Path(__file__).resolve().parent / "static"
_CHUNK = 1 << 20  # 1 MiB upload chunks

JOBS: dict[str, dict] = {}
PREVIEWS: dict[str, dict] = {}  # token -> {path, dir, count, duration, ready, started}
PULLS: dict[str, dict] = {}     # pull id -> {status, pct, name, path, error} for a Drive download
_LOCK = threading.Lock()

app = FastAPI(title="ClipSmith", docs_url=None, redoc_url=None)


# --------------------------------------------------------------- who may connect
# Tailscale hands out addresses from the CGNAT range 100.64.0.0/10, so "my own
# network" is a range check rather than a list to keep up to date. Loopback always
# passes: the machine running the server may use it however it happens to be bound.
_TAILNET = ipaddress.ip_network("100.64.0.0/10")
_GATE = {"on": False}          # launch() turns this on for --tailnet


def _peer(request: Request) -> str:
    ip = (request.client.host if request.client else "") or ""
    return "127.0.0.1" if ip in ("::1", "::ffff:127.0.0.1") else ip


def _peer_ok(ip: str) -> bool:
    """This machine, or any address Tailscale could have handed out."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_loopback or a in _TAILNET


def _is_tailnet(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in _TAILNET
    except ValueError:
        return False


@app.middleware("http")
async def _tailnet_gate(request: Request, call_next):
    """Refuse anyone off the tailnet before any route — and any token — runs.

    The app has no login, so this gate is the whole difference between "my phone
    can drive it" and "anything on the Wi-Fi can post to my accounts".
    """
    if _GATE["on"] and not _peer_ok(_peer(request)):
        return JSONResponse({"detail": "ClipSmith is tailnet-only — this address "
                                       "is not on your Tailscale network"}, status_code=403)
    return await call_next(request)


def _local_v4() -> list[str]:
    """Every IPv4 this machine answers on, for the startup log."""
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    seen, out = set(), []
    for i in infos:
        ip = i[4][0]
        if ip not in seen:
            seen.add(ip)
            out.append(ip)
    return out


class JobRequest(BaseModel):
    src: str
    max_clips: int | None = None
    clip_min: float | None = None
    clip_max: float | None = None
    whisper: str | None = None
    model: str | None = None
    emojis: bool | None = None
    trim_start: float | None = None
    trim_end: float | None = None
    reframe_mode: str | None = None      # "face" | "action" | "region" | "split"
    region: list[float] | None = None    # [x, y, w, h] fractions 0..1 (split: the facecam box)
    region2: list[float] | None = None   # split mode: the gameplay box
    style: str | None = None             # "auto" | "gaming" | "talking"
    res: str | None = None               # "720" | "1080" | "1440" export preset
    auto_zoom: bool | None = None        # #4 push-in
    music: bool | None = None            # #14 background music + sfx
    cta: str | None = None               # #5 outro call-to-action text ("" = off)
    spikes: list | None = None           # live-mode windows [[t0,t1],…] to clip around
    wm_url: str | None = None            # campaign watermark link, burned in over clips
    wm_pos: str | None = None            # top_left|…|bottom_right
    wm_scale: float | None = None        # width as a percent of the clip width (3-40)
    wm_opacity: float | None = None      # opacity as a percent (10-100)
    hook: str | None = None              # exact on-screen banner, replaces the model's hook
    caption_ranges: list | None = None   # subtitle only these [start,end] windows; [] = no captions
    prelude: list | None = None          # [start,end] windows spliced ahead of the source as a cold open
    hook_scale: float | None = None      # banner font size multiplier (1.0 = the measured default)
    hook_mv: int | None = None           # banner distance from the top in px (0 = auto)
    hook_show: float | None = None       # banner leaves after this many seconds (0 = whole clip)


class ProbeRequest(BaseModel):
    src: str


class FrameRequest(BaseModel):
    src: str
    time: float = 0.0


def _check_src(src: str) -> None:
    if not src:
        raise HTTPException(400, "No source provided.")
    if not src.startswith(("http://", "https://")) and not Path(src).exists():
        raise HTTPException(400, f"File not found: {src}")


@app.post("/api/probe")
def probe(req: ProbeRequest) -> dict:
    """Look up duration/title before the run so the UI can show a section picker.
    Local files also get a preview token so the page can stream them for scrubbing."""
    src = req.src.strip()
    _check_src(src)
    if src.startswith("http"):
        import yt_dlp

        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(src, download=False)
        except Exception as exc:
            raise HTTPException(400, f"Could not read that URL: {str(exc)[:200]}")
        return {"duration": info.get("duration"), "title": info.get("title") or src,
                "preview_token": None}
    p = Path(src).expanduser().resolve()
    try:
        info = probe_video(p)
    except Exception as exc:
        raise HTTPException(400, f"Could not read that file: {exc}")
    token = uuid.uuid4().hex
    dur = info["duration"]
    PREVIEWS[token] = {"path": p, "dir": load_config().work_dir / "thumbs" / token,
                       "duration": dur, "count": max(8, min(120, int(round(dur / 2)))),
                       "ready": False, "started": False}
    while len(PREVIEWS) > 20:
        PREVIEWS.pop(next(iter(PREVIEWS)))
    return {"duration": dur, "title": p.name, "preview_token": token}


def _gen_thumbs(entry: dict) -> None:
    """Grab one JPEG per timeline tile using fast input seeking."""
    from .util import run_ffmpeg

    p, d, n, dur = entry["path"], entry["dir"], entry["count"], entry["duration"]
    try:
        d.mkdir(parents=True, exist_ok=True)
        for i in range(n):
            t = (i + 0.5) * dur / n
            run_ffmpeg(["-ss", f"{t:.2f}", "-i", str(p), "-frames:v", "1",
                        "-vf", "scale=160:-2", "-q:v", "6", str(d / f"{i:03d}.jpg")],
                       desc=f"thumb {i + 1}/{n}")
        entry["ready"] = True
        log.info("generated %d thumbnails for %s", n, p.name)
    except Exception as exc:
        log.warning("thumbnail generation failed: %s", exc)
        entry["failed"] = True


@app.get("/api/thumbs/{token}")
def thumbs_status(token: str) -> dict:
    entry = PREVIEWS.get(token)
    if not entry:
        raise HTTPException(404, "Unknown preview token")
    if not entry["started"]:
        entry["started"] = True
        threading.Thread(target=_gen_thumbs, args=(entry,), daemon=True).start()
    return {"count": entry["count"], "ready": entry["ready"], "failed": entry.get("failed", False)}


@app.get("/api/thumbs/{token}/{idx}")
def thumb_file(token: str, idx: int) -> FileResponse:
    entry = PREVIEWS.get(token)
    f = entry["dir"] / f"{idx:03d}.jpg" if entry else None
    if not f or not f.exists():
        raise HTTPException(404, "Thumbnail not ready")
    return FileResponse(f, media_type="image/jpeg")


@app.get("/api/preview/{token}")
def preview(token: str) -> FileResponse:
    entry = PREVIEWS.get(token)
    p = entry["path"] if entry else None
    if not p or not p.exists():
        raise HTTPException(404, "Preview expired")
    mt = {".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
          ".ts": "video/mp2t"}.get(p.suffix.lower(), "video/mp4")
    return FileResponse(p, media_type=mt)


@app.post("/api/frame")
def frame(req: FrameRequest) -> FileResponse:
    """One full-size JPEG for drawing a crop-region box on. For URLs this
    section-downloads ~6 s around the timestamp just to grab the frame."""
    from .ingest import download_url, is_url
    from .util import run_ffmpeg

    src = req.src.strip()
    _check_src(src)
    t = max(0.0, float(req.time or 0.0))
    cfg = load_config()
    fdir = cfg.work_dir / "thumbs" / "frames"
    fdir.mkdir(parents=True, exist_ok=True)
    out = fdir / (hashlib.sha1(f"{src}|{t:.1f}".encode()).hexdigest()[:16] + ".jpg")
    if out.exists() and out.stat().st_size > 0:
        return FileResponse(out, media_type="image/jpeg")
    try:
        if is_url(src):
            tmp = fdir / f"tmp_{out.stem}"
            tmp.mkdir(exist_ok=True)
            t0 = max(0.0, t - 3.0)
            try:
                download_url(src, tmp / "source.mp4", section=(t0, t0 + 6.0))
                run_ffmpeg(["-ss", f"{min(3.0, t):.2f}", "-i", str(tmp / "source.mp4"),
                            "-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "3", str(out)],
                           desc="region frame")
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        else:
            run_ffmpeg(["-ss", f"{t:.2f}", "-i", src, "-frames:v", "1",
                        "-vf", "scale=1280:-2", "-q:v", "3", str(out)], desc="region frame")
    except Exception as exc:
        raise HTTPException(400, f"Could not grab a frame: {str(exc)[:200]}")
    if not out.exists():
        raise HTTPException(400, "Could not grab a frame from that source.")
    return FileResponse(out, media_type="image/jpeg")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    """no-store on the page: it is markup for app.css + app.js, and a stale
    cached copy renders the old (or unstyled) UI after an update."""
    return HTMLResponse((STATIC / "index.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store"})


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)) -> dict:
    cfg = load_config()
    updir = cfg.work_dir / "uploads"
    updir.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or "upload.mp4").suffix or ".mp4"
    dest = updir / f"{uuid.uuid4().hex[:8]}-{slugify(Path(file.filename or 'video').stem)}{suffix}"
    with dest.open("wb") as fh:
        while True:
            chunk = await file.read(_CHUNK)
            if not chunk:
                break
            fh.write(chunk)
    log.info("uploaded %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
    return {"path": str(dest), "name": file.filename}


@app.post("/api/jobs")
def create_job(req: JobRequest) -> dict:
    src = req.src.strip()
    _check_src(src)
    if req.trim_end is not None and float(req.trim_end) <= max(0.0, float(req.trim_start or 0.0)):
        raise HTTPException(400, "Trim end must be after trim start.")

    mode = (req.reframe_mode or "face").lower()
    if mode not in ("face", "action", "region", "split"):
        raise HTTPException(400, "reframe_mode must be 'face', 'action', 'region' or 'split'.")

    def _clamp_box(r: list | None) -> list[float] | None:
        if r is None:
            return None
        if len(r) != 4 or not all(isinstance(v, (int, float)) for v in r):
            return None
        x, y, w, h = (float(v) for v in r)
        w = min(max(w, 0.05), 1.0)          # clamp into a sane window instead of rejecting
        h = min(max(h, 0.05), 1.0)
        x = min(max(x, 0.0), 1.0 - w)
        y = min(max(y, 0.0), 1.0 - h)
        return [x, y, w, h]

    region = region2 = None
    if mode == "region":
        region = _clamp_box(req.region)
        if region is None:
            raise HTTPException(400, "Draw the gameplay box on the framing frame first, then start again.")
    elif mode == "split":
        region = _clamp_box(req.region)
        region2 = _clamp_box(req.region2)
        # boxes are now optional — with none drawn the pipeline auto-detects the
        # facecam PIP per clip (draw them to override the detector)
    style = (req.style or "auto").lower()
    if style not in ("auto", "gaming", "talking"):
        raise HTTPException(400, "style must be auto, gaming or talking.")

    cfg = load_config(max_clips=req.max_clips, clip_min=req.clip_min, clip_max=req.clip_max,
                      whisper_model=req.whisper, model=req.model, emojis=req.emojis,
                      trim_start=req.trim_start, trim_end=req.trim_end,
                      reframe_mode=mode, region=region, region2=region2, style=style,
                      resolution=req.res, auto_zoom=req.auto_zoom,
                      music=req.music, sfx=req.music,
                      spikes=(req.spikes if req.spikes else None))
    if req.cta is not None:
        cfg.cta_text = req.cta
    if req.hook is not None:
        cfg.hook_override = req.hook.strip()[:120]
    if req.caption_ranges is not None:
        cfg.caption_ranges = [[max(0.0, float(a)), float(b)] for a, b in req.caption_ranges][:12]
    if req.prelude is not None:
        cfg.prelude = [[max(0.0, float(a)), float(b)] for a, b in req.prelude][:6]
    if req.hook_scale is not None:
        cfg.hook_scale_pct = max(50, min(300, round(float(req.hook_scale) * 100)))
    if req.hook_mv is not None:
        cfg.hook_margin_v = max(0, int(req.hook_mv))
    if req.hook_show is not None:
        cfg.hook_show_s = max(0.0, float(req.hook_show))
    if req.wm_url:
        # Fetched now, not at render time: a dead or non-image link should fail the
        # request with a reason, not a job halfway through its first clip.
        from . import watermark as wm_mod
        try:
            cfg.wm_path = str(wm_mod.fetch(req.wm_url, cfg.work_dir))
        except wm_mod.WatermarkError as exc:
            raise HTTPException(400, str(exc))
        if req.wm_pos:
            cfg.wm_pos = wm_mod.normalize_pos(req.wm_pos)
        if req.wm_scale is not None:
            cfg.wm_scale = min(40, max(3, float(req.wm_scale))) / 100
        if req.wm_opacity is not None:
            cfg.wm_opacity = min(100, max(10, float(req.wm_opacity))) / 100
    job = make_job(cfg.work_dir, src)
    jid = job.dir.name
    with _LOCK:
        JOBS[jid] = {"dir": str(job.dir), "status": "running", "error": None}

    def target() -> None:
        try:
            run_pipeline(src, cfg, job=job)
            with _LOCK:
                JOBS[jid]["status"] = "done"
        except Exception as exc:  # surfaced to the UI via JOBS
            log.exception("job %s failed", jid)
            with _LOCK:
                JOBS[jid]["status"] = "error"
                JOBS[jid]["error"] = str(exc)

    threading.Thread(target=target, daemon=True).start()
    return {"job_id": jid}


def _job_dir(jid: str) -> Path | None:
    """Job dir from the live registry, falling back to work/<jid> on disk
    so finished jobs survive a server restart."""
    with _LOCK:
        meta = JOBS.get(jid)
    if meta:
        return Path(meta["dir"])
    if jid != Path(jid).name or jid.startswith("."):
        return None
    d = load_config().work_dir / jid
    return d if d.is_dir() else None


@app.get("/api/jobs/{jid}/progress")
def progress(jid: str) -> dict:
    d = _job_dir(jid)
    if not d:
        raise HTTPException(404, "Unknown job")
    with _LOCK:
        meta = JOBS.get(jid)
    status = meta["status"] if meta else ("done" if (d / "clips.json").exists() else "unknown")
    error = meta["error"] if meta else None
    prog = {}
    pp = d / "progress.json"
    if pp.exists():
        try:
            prog = load_json(pp)
        except Exception:
            prog = {}
    return {"status": status, "error": error, "progress": prog}


@app.get("/api/jobs/{jid}/result")
def result(jid: str) -> dict:
    d = _job_dir(jid)
    if not d:
        raise HTTPException(404, "Unknown job")
    cj = d / "clips.json"
    if not cj.exists():
        raise HTTPException(409, "Result not ready yet")
    data = load_json(cj)
    for c in data.get("clips", []):
        c["url"] = f"/api/jobs/{jid}/clip/{Path(c['file']).name}"
    return data


@app.get("/api/jobs")
def job_list() -> dict:
    """Every finished run on disk, newest first. The grid shows one run at a time
    and a batch replaces it video by video, so this is how earlier videos' clips
    stay reachable without clipping anything again."""
    cfg = load_config()
    rows: list[dict] = []
    dirs = [p for p in cfg.work_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
    for d in sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True)[:60]:
        cj = d / "clips.json"
        if not cj.exists():
            continue
        try:
            clips = load_json(cj).get("clips", [])
        except Exception:
            continue
        rows.append({"job_id": d.name,
                     "video": re.sub(r"^\d{8}-\d{6}-", "", d.name),
                     "clips": len(clips),
                     "modified": d.stat().st_mtime})
    return {"jobs": rows}


@app.get("/api/jobs/{jid}/clip/{fname}")
def clip(jid: str, fname: str) -> FileResponse:
    d = _job_dir(jid)
    if not d:
        raise HTTPException(404, "Unknown job")
    safe = Path(fname).name
    if safe != fname or not safe.endswith(".mp4"):
        raise HTTPException(400, "Bad filename")
    f = d / "clips" / safe
    if not f.exists():
        raise HTTPException(404, "Clip not found")
    return FileResponse(f, media_type="video/mp4")


@app.get("/api/jobs/{jid}/zip")
def job_zip(jid: str) -> FileResponse:
    """Every clip of one finished run as a single download — grabbing five
    files one by one is the annoying part of a good batch."""
    d = _job_dir(jid)
    if not d:
        raise HTTPException(404, "Unknown job")
    cdir = d / "clips"
    files = sorted(cdir.glob("*.mp4")) if cdir.is_dir() else []
    if not files:
        raise HTTPException(404, "No clips in that job")
    out = d / "clips.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for f in files:
            z.write(f, f.name)
    return FileResponse(out, media_type="application/zip", filename=f"{d.name}-clips.zip")


# ── clip library: every finished clip on disk, reachable after a restart ──────
# The live-session registry (LIVE) is in memory, so without this a clip cut
# during yesterday's watch is invisible the moment the server restarts even
# though its mp4 is still on disk. The library scans work/ on demand instead.

@app.get("/api/library")
def library_list() -> dict:
    """Index of every rendered clip under work/ — live spikes and VOD runs —
    newest first, each with creator, date, score and a stable relative id."""
    cfg = load_config()
    try:
        rows = library.scan(cfg.work_dir)
    except Exception as exc:
        raise HTTPException(500, f"Library scan failed: {str(exc)[:150]}")
    return {"clips": rows}


@app.get("/api/library/clip")
def library_clip(id: str) -> FileResponse:
    """Stream one library clip by its work-dir-relative id — works for live
    and VOD clips alike, with or without the originating session in memory."""
    cfg = load_config()
    try:
        f = library.safe_path(cfg.work_dir, id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return FileResponse(f, media_type="video/mp4")


@app.get("/api/library/zip")
def library_zip(kind: str = "", creator: str = "", date: str = "") -> FileResponse:
    """The Library's current view as one download: every clip matching the
    kind (live|vod), creator and/or day filter — no filter means everything the
    Library shows. Entries keep their relative paths, so clips from different
    sessions never collide inside the zip."""
    cfg = load_config()
    rows = library.scan(cfg.work_dir)
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    if creator:
        rows = [r for r in rows if r["creator"] == creator]
    if date:
        rows = [r for r in rows if r.get("date") == date]
    if not rows:
        raise HTTPException(404, "No clips match that filter")
    if len(rows) > 200:
        raise HTTPException(400, f"That is {len(rows)} clips — narrow the filter "
                                 "(a zip holds at most 200)")
    out = cfg.work_dir / "library-clips.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for r in rows:
            z.write(library.safe_path(cfg.work_dir, r["id"]), r["id"])
    return FileResponse(out, media_type="application/zip", filename=out.name)


class RehookRequest(BaseModel):
    id: int
    hook: str
    words: list[str] | None = None


def _window_words(d: Path, clip: dict) -> list[dict]:
    """The transcript words inside a clip window. clips.json keeps them out to stay
    lean, but a hook re-cut re-renders the captions too, so they come back from the
    job's transcript.json."""
    tp = d / "transcript.json"
    out: list[dict] = []
    if not tp.exists():
        return out
    try:
        tr = load_json(tp)
        for seg in tr.get("segments", []):
            for w in seg.get("words", []):
                if clip["start"] - 0.05 <= w["start"] <= clip["end"] + 0.05:
                    out.append(w)
    except Exception:
        return []
    return out


@app.post("/api/jobs/{jid}/rehook")
def rehook(jid: str, req: RehookRequest) -> dict:
    """Swap a clip's burned-in hook and re-render that one clip — the way clippers
    A/B an opening: the body never changes, only the first seconds do."""
    d = _job_dir(jid)
    if not d:
        raise HTTPException(404, "Unknown job")
    cj = d / "clips.json"
    if not cj.exists():
        raise HTTPException(404, "No result for this job")
    result = load_json(cj)
    clip = next((c for c in result.get("clips", []) if c.get("id") == req.id), None)
    if clip is None:
        raise HTTPException(404, "No clip with that id")
    hook = (req.hook or "").strip()
    if not 8 <= len(hook) <= 72:
        raise HTTPException(400, "a hook is a full thought: 8-72 characters")
    # the renderer drops a banner it cannot make into a clean question or bold
    # claim, so say so here rather than re-cutting a clip to nothing
    if not hooktext.is_hooky(hook):
        why = "; ".join(hooktext.problems(hooktext.polish(hook))) or "not a question or a claim"
        raise HTTPException(400, f"that hook would not burn: {why}")
    if not clip.get("plan"):
        raise HTTPException(409, "this job predates hook re-cuts — run it again to get them")
    rc = result.get("render_cfg") or {}
    from .render import render_clip
    from .util import Job, save_json
    clip["hook_text"] = hook
    clip["hook_words"] = [str(w).strip() for w in (req.words or []) if str(w).strip()][:2]
    clip["rehook"] = {"status": "rendering"}
    save_json(cj, result)

    def target() -> None:
        try:
            cfg = load_config(**rc)
            clip["words"] = _window_words(d, clip)
            render_clip(Job(d.parent, d.name), cfg, clip, clip["plan"])
            clip["rehook"] = {"status": "done", "ts": time.time()}
            log.info("rehook: clip %s of %s re-rendered", clip["id"], d.name)
        except Exception as exc:
            clip["rehook"] = {"status": "error", "msg": str(exc)[:200]}
            log.warning("rehook failed for %s clip %s: %s", d.name, clip["id"], str(exc)[:160])
        finally:
            clip.pop("words", None)
            save_json(cj, result)

    threading.Thread(target=target, daemon=True).start()
    return {"ok": True, "status": "rendering"}


@app.get("/api/models")
def models() -> dict:
    cfg = load_config()
    try:
        from openai import OpenAI

        client = OpenAI(base_url=cfg.base_url, api_key="lm-studio", timeout=5)
        ids = [m.id for m in client.models.list().data]
        return {"ok": True, "models": ids, "default": cfg.model, "base_url": cfg.base_url}
    except Exception as exc:
        return {"ok": False, "models": [cfg.model], "default": cfg.model,
                "base_url": cfg.base_url, "error": str(exc)}


# ── live mode: watch chat, record the stream, clip every spike as it happens ──
class LiveRequest(BaseModel):
    channel: str
    minutes: float = 30.0            # <= 0 → keep watching until the UI stops it
    auto_clip: bool = True           # record the live video and cut each spike now
    res: str | None = None           # export preset for the auto-clips
    zoom: bool | None = None
    music: bool | None = None
    cta: str | None = None


@app.get("/api/live/suggest")
def live_suggest(q: str = "", limit: int = 6) -> dict:
    """Typeahead for the live search box, with each channel's live status."""
    from . import twitch
    try:
        return twitch.suggest(q, limit=limit)
    except Exception as exc:
        raise HTTPException(502, f"Twitch lookup failed: {str(exc)[:150]}")


@app.get("/api/live/channel")
def live_channel(name: str = "") -> dict:
    from . import twitch
    try:
        return twitch.channel_info(name)
    except Exception as exc:
        raise HTTPException(502, f"Twitch lookup failed: {str(exc)[:150]}")


LIVE: dict[str, dict] = {}


def _live_chat(state: dict, a: float, b: float, pad: float = 180.0) -> dict | None:
    """The messages we actually watched, shaped like a VOD chat replay so an
    auto-clip carries real bubbles from its own spike (a wide window either side
    keeps the baseline honest — flat chat gets no overlay)."""
    bins, bin_s = state.get("bins"), state.get("bin_s")
    if not bins or not bin_s:
        return None
    lo = max(0, int((a - pad) / bin_s))
    hi = int((b + pad) / bin_s)
    idx = list(range(lo, hi + 1))
    return {"bin": bin_s, "start": round(lo * bin_s - a, 2),   # in cut-relative time
            "msgs": [bins.get(i, [0, 0, []])[0] for i in idx],
            "hype": [bins.get(i, [0, 0, []])[1] for i in idx],
            "texts": [bins.get(i, [0, 0, []])[2] for i in idx]}


def _densest_stretch(lines: list[str], length: float):
    """The (start, end) stretch of `length` seconds holding the most transcript
    words — the talking-heavy part of the window, as a candidate for the picker."""
    spans = []
    for l in lines:
        m = re.match(r"\[(\d+\.?\d*)-(\d+\.?\d*)\]", l)
        if m:
            spans.append((float(m.group(1)), float(m.group(2))))
    if not spans:
        return None
    lo = min(s for s, _ in spans)
    hi = max(e for _, e in spans)
    best, best_w = None, -1.0
    t = lo
    while t + length <= hi + 0.01:
        w = sum(min(e, t + length) - max(s, t) for s, e in spans
                if e > t and s < t + length)
        if w > best_w:
            best_w, best = w, (round(t, 1), round(t + length, 1))
        t += 2.0
    return best if best_w > 0 else None


def _tighten_window(cfg, raw: Path, a: float, b: float, min_len: float = 0.0):
    """Ask the local model where inside a spike window the moment actually lives
    and re-cut the window to just that range. Windows grow around a chat or audio
    spike, and a spike is when people REACT — the highlight itself usually sits a
    little earlier. Any failure, silence or unhelpful answer keeps the original
    window: tightening is a bonus, never a blocker. A pick that would land under
    ``min_len`` is refused — the length floor outranks the tighter cut."""
    try:
        from .llm import LLM
        from .transcribe import get_whisper

        span = b - a
        segs, _info = get_whisper(cfg).transcribe(str(raw), beam_size=3)
        lines = [f"[{s.start:.1f}-{s.end:.1f}] {s.text.strip()}"
                 for s in segs if (s.text or "").strip()]
        if not lines:
            return a, b, raw                     # silent window: nothing to aim at
        words = sum(len(l.split(" ", 1)[1].split()) for l in lines if " " in l)
        if words < 20:
            return a, b, raw                     # near-silent: no moment to re-aim at
        # A local model that rambles in prose still answers a multiple-choice
        # question: enumerate candidate windows and take the letter it picks.
        cands = [(0.0, span), (0.0, round(span * 0.6, 1)),
                 (round(span * 0.4, 1), span), (round(span * 0.25, 1), round(span * 0.75, 1))]
        dense = _densest_stretch(lines, span * 0.6)
        if dense:
            cands.append(dense)
        letters = "ABCDE"
        opts = "\n".join(f"{letters[i]}={c[0]:.0f}-{c[1]:.0f}s" for i, c in enumerate(cands))
        system = ('You pick the best moment inside a clip window: the 8-45s stretch holding the '
                  'highlight (the reaction, the line, the action). Options below are second '
                  'ranges within the window. Think as long as you need, then end your reply with '
                  'exactly one line: Letter: X where X is the best option.')
        pick = None
        try:
            raw_out = LLM(cfg).chat(
                system, f"Window: {span:.0f}s.\nTranscript:\n" + "\n".join(lines)[:4000] +
                f"\n\nOptions:\n{opts}\n\nEnd your reply with exactly one line: Letter: X",
                temperature=0.0, max_tokens=1200)
            m = (re.search(r"Letter:\s*([A-E])", raw_out or "")
                 or re.search(r"\b([A-E])\b", (raw_out or "")[-400:]))
            if m:
                pick = letters.index(m.group(1))
        except Exception as exc:
            log.info("live: tightening pick skipped (%s)", str(exc)[:100])
        if pick is None:
            # this local model thinks in prose and LM Studio may ignore the
            # thinking-off kwarg — never let its mood decide whether the clip
            # gets tightened: the densest talking stretch picks by default
            pick = len(cands) - 1 if dense else 0
        s0, s1 = cands[pick]
        if not (0.0 <= s0 < s1 <= span + 0.5):
            return a, b, raw
        new_len = s1 - s0
        if new_len < 8.0 or new_len > span * 0.85:
            return a, b, raw                     # not a meaningful tightening
        if min_len and new_len < min_len:
            return a, b, raw                     # would cut under the length floor
        tight = raw.with_name("window_tight.mp4")
        run_ffmpeg(["-ss", f"{s0:.3f}", "-to", f"{s1:.3f}", "-i", str(raw),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-c:a", "aac", "-b:a", "192k", str(tight)], desc="tighten window")
        if tight.exists() and tight.stat().st_size > 0:
            log.info("live: window tightened %.0fs → %.0fs (pick %s)", span, new_len,
                     letters[pick])
            return a + s0, a + s1, tight
    except Exception as exc:
        log.info("live: tightening skipped (%s)", str(exc)[:120])
    return a, b, raw


def _make_clip(entry: dict, spike: dict, row: dict) -> None:
    """Cut one spike out of the live buffer and run the whole pipeline on it."""
    from . import live as live_mod
    from .pipeline import run_pipeline

    rec = entry.get("rec")
    if rec is None:
        row.update(status="error", error="the recorder never started")
        return
    row["status"] = "cutting"
    a, b = live_mod.clip_window(spike, entry["pre"], entry["post"])
    # Chat reacts AFTER the moment worth clipping, so a short window must grow
    # BACKWARDS — the lead-in is where the event lives, not the tail after chat
    # calms. CLIPSMITH_LIVE_CLIP_MIN is the floor the window is grown back to.
    min_len = float(entry.get("min_len") or 0.0)
    if min_len and b - a < min_len:
        a = max(0.0, b - min_len)
        # a spike in the first seconds of the recording has no footage to grow
        # BACK into — grow the TAIL forward to the floor instead; the wait below
        # holds the cut until that footage lands on disk, so a short moment
        # makes the clip longer rather than shipping it under length
        if b - a < min_len:
            b = a + min_len
    row["t0"], row["t1"] = round(a, 1), round(b, 1)
    deadline = time.time() + 120          # wait for the post-roll to land on disk
    while rec.now() < b + 1.0 and time.time() < deadline and not entry["stop"]:
        time.sleep(0.5)
    if rec.now() < a + 5.0:
        row.update(status="error",
                   error=rec.info()["error"] or "nothing was recorded for that moment")
        return
    job = Job(Path(entry["dir"]) / "spikes", f"spike{row['n']:02d}")
    row["dir"] = str(job.dir)
    raw = job.dir / "window.mp4"
    try:
        rec.cut(a, b, raw)
    except Exception as exc:
        row.update(status="error", error=f"could not cut that window: {str(exc)[:160]}")
        log.warning("live auto-clip: %s", row["error"])
        return
    cfg = load_config(max_clips=1, clip_min=8.0, clip_max=900.0,
                      style="gaming", editor=False, score_threshold=0,
                      resolution=entry["res"], auto_zoom=entry["zoom"],
                      music=entry["music"], sfx=entry["music"])
    if entry.get("tighten", True):
        # the window is grown around a spike, but the moment is somewhere inside
        # it — let the local model point at it and re-cut to just that range
        a, b, raw = _tighten_window(cfg, raw, a, b, min_len)
        row["t0"], row["t1"] = round(a, 1), round(b, 1)
    span = max(6.0, b - a)
    # whole_clip keeps the (tightened) window as-is: the candidate pass must not
    # re-trim a window the model already picked
    cfg.spikes = [[0.0, span]]
    cfg.clip_min = min(12.0, span * 0.5)
    cfg.clip_max = span + 10.0
    cfg.cta_text = entry["cta"]
    row["status"] = "rendering"
    try:
        _, clips = run_pipeline(str(raw), cfg, job=job,
                                chat=_live_chat(entry["state"], a, b))
    except Exception as exc:
        row.update(status="error", error=str(exc)[:200])
        log.warning("live auto-clip render failed: %s", row["error"])
        return
    if not clips:
        row.update(status="error", error="nothing worth clipping in that window")
        return
    c = clips[0]
    row.update(status="done", file=c["file"], title=c.get("title") or "",
               hook=c.get("hook_text") or "", score=c.get("score"),
               breakdown=c.get("breakdown"), duration=round(c["end"] - c["start"], 1))
    log.info("live auto-clip %d → %s (%s)", row["n"], row["title"] or "clip",
             Path(c["file"]).name)


def _clip_worker(entry: dict) -> None:
    """One clip at a time: cutting is instant, rendering is CPU work, and a live
    stream produces spikes faster than we can render them."""
    q: queue.Queue = entry["queue"]
    while True:
        item = q.get()
        if item is None:
            break
        row = entry["rows"].get(item[0])
        if row is None:
            continue
        try:
            _make_clip(entry, item[1], row)
        except Exception as exc:            # never let one bad spike kill the queue
            row.update(status="error", error=str(exc)[:200])
            log.exception("live auto-clip failed")
        entry["pending"] = q.qsize()
    entry["pending"] = 0
    if entry.get("rec"):
        entry["rec"].stop()                 # keep recording until the last one is cut


def _on_spike(entry: dict, spike: dict) -> None:
    """Queue a freshly settled spike — unless it's a second wave of the same moment."""
    from . import live as live_mod

    if not entry["auto"]:
        log.info("live: spike at %s noted, auto-clip is off", fmt_clock(spike["raw0"]))
        return
    if spike.get("src") == "audio":
        entry.setdefault("_audio_spikes", []).append(dict(spike))
    a, b = live_mod.clip_window(spike, entry["pre"], entry["post"])
    for r in entry["clips"]:
        # a 15 s gap counts as the same moment: chat re-fires on one event, and
        # two clips of it is waste, not variety
        if r["t1"] + 15 > a and r["t0"] - 15 < b:
            log.info("live: spike at %.0fs sits inside another clip's moment — skipped",
                     spike["raw0"])
            return
    key = int(spike["t0"])
    row = {"n": len(entry["clips"]) + 1, "t0": round(a, 1), "t1": round(b, 1),
           "raw0": spike["raw0"], "raw1": spike["raw1"], "peak": spike["peak"],
           "msgs": spike["msgs"], "hype": spike["hype"], "status": "queued",
           "src": spike.get("src", "chat"),
           "title": "", "hook": "", "score": None, "file": None, "error": None,
           "duration": None, "dir": None, "breakdown": None}
    entry["rows"][key] = row
    entry["clips"].append(row)
    entry["queue"].put((key, spike))
    entry["pending"] = entry["queue"].qsize()
    log.info("live: queued clip %d for the spike at %s", row["n"], fmt_clock(a))


def _live_thread(entry: dict) -> None:
    from . import live as live_mod

    if entry["auto"] or entry["platform"] == "tiktok":
        rec = liverec.Recorder(entry["target"], entry["dir"], keep_s=entry["buffer"] * 60.0,
                               sessionid=entry.get("sessionid", ""),
                               idc=entry.get("idc", ""))
        entry["rec"] = rec
        rec.start()
        threading.Thread(target=_clip_worker, args=(entry,), daemon=True).start()
        if entry.get("energy"):
            # a second spike source: the stream's own loudness, which lands before
            # chat does — loud means clip
            threading.Thread(target=lambda: live_mod.watch_energy(
                rec, on_spike=lambda w: _on_spike(entry, w),
                should_stop=lambda: entry["stop"]
                or entry["status"] in ("done", "error")), daemon=True).start()

    def prog(elapsed: float, total: int, spikes: list) -> None:
        entry["elapsed"] = round(elapsed, 1)
        entry["msgs"] = total
        # chat spikes arrive from the feed; loudness spikes were queued straight
        # into _audio_spikes — the list on screen is both, oldest first
        entry["spikes"] = [dict(s) for s in spikes] + \
            [dict(s) for s in entry.get("_audio_spikes", [])]
        if entry.get("rec"):
            entry["rec_info"] = entry["rec"].info()

    try:
        if entry["platform"] == "tiktok":
            # TikTok live has no IRC: the guest WebSocket feed (TikTokLive) supplies
            # chat when it can connect, and recording + Clip now work regardless.
            def _chat() -> None:
                try:
                    res = live_mod.watch_tiktok_chat(
                        entry["channel"], minutes=entry["minutes"],
                        report_every=1.0, on_progress=prog,
                        on_spike=lambda w: _on_spike(entry, w),
                        on_stream_url=lambda u: (entry["rec"].set_url(u)
                                                 if entry.get("rec") else None),
                        should_stop=lambda: entry["stop"], state=entry["state"],
                        sessionid=entry.get("sessionid", ""),
                        idc=entry.get("idc", ""))
                    entry["spikes"] = res["spikes"]
                    entry["msgs"] = res["total_msgs"]
                    if res.get("error"):
                        entry["chat_error"] = res["error"]
                except Exception as exc:
                    entry["chat_error"] = str(exc)[:200]
                    log.warning("live: tiktok chat feed failed: %s", str(exc)[:160])

            threading.Thread(target=_chat, daemon=True).start()
            t0 = time.time()
            while not entry["stop"] and time.time() - t0 < entry["minutes"] * 60:
                time.sleep(1.0)
                prog(time.time() - t0, entry.get("msgs", 0), entry.get("spikes", []))
            entry["status"] = "done"
        else:
            res = live_mod.watch(entry["channel"], minutes=entry["minutes"],
                                 out_path=entry["path"], report_every=1.0, on_progress=prog,
                                 on_spike=lambda w: _on_spike(entry, w),
                                 should_stop=lambda: entry["stop"], state=entry["state"])
            entry["spikes"] = res["spikes"]
            entry["msgs"] = res["total_msgs"]
            entry["elapsed"] = res["duration"]
            entry["status"] = "done"
    except Exception as exc:  # surfaced to the UI via status
        log.warning("live watch failed: %s", str(exc)[:200])
        entry["status"] = "error"
        entry["error"] = str(exc)[:300]
    finally:
        if entry.get("rec"):
            entry["queue"].put(None)        # drain, then the worker stops the recorder


@app.post("/api/live/watch")
def live_watch(req: LiveRequest) -> dict:
    raw_in = req.channel.strip()
    platform, ch = "twitch", ""
    if raw_in.lower().startswith(("http://", "https://")):
        low = raw_in.lower()
        if "tiktok.com" in low:
            platform = "tiktok"
            m = re.search(r"@([a-z0-9_.\-]{2,30})", low)
            ch = m.group(1) if m else "tiktok-live"
        elif "twitch.tv" in low:
            m = re.search(r"twitch\.tv/([a-z0-9_]{3,30})", low)
            if not m:
                raise HTTPException(400, "Couldn't read a channel out of that link.")
            ch = m.group(1)
        else:
            raise HTTPException(400, "Only Twitch and TikTok live links are supported here.")
    else:
        ch = raw_in.lstrip("#").lower()
        if not re.fullmatch(r"[a-z0-9_]{3,30}", ch):
            raise HTTPException(400, "Channel name must be 3-30 letters/numbers/underscores — "
                                     "or paste a TikTok live link.")
    # the recorder follows the link itself on TikTok; a Twitch handle keeps its url
    target = raw_in if platform == "tiktok" else ch
    raw = float(req.minutes if req.minutes is not None else 30)
    until_stop = raw <= 0
    minutes = 1440.0 if until_stop else min(max(raw, 1.0), 1440.0)
    base = load_config()
    lid = uuid.uuid4().hex[:10]
    d = base.work_dir / "live" / f"{ch}-{lid}"
    d.mkdir(parents=True, exist_ok=True)
    # the clip library reads this back after a restart: it is what makes the
    # session's channel and date exact instead of inferred from the folder name
    save_json(d / "session.json", {
        "live_id": lid, "channel": ch, "platform": platform, "target": target,
        "started": time.time(), "minutes": minutes, "auto_clip": bool(req.auto_clip),
        "res": req.res or base.resolution})
    entry = {"id": lid, "channel": ch, "platform": platform, "target": target,
             "minutes": minutes, "until_stop": until_stop,
             "status": "watching",
             "elapsed": 0.0, "msgs": 0, "spikes": [], "error": None, "stop": False,
             "path": str(d / "spikes.json"), "started": time.time(), "dir": str(d),
             "auto": bool(req.auto_clip), "pre": base.live_pre, "post": base.live_post,
             "min_len": base.live_clip_min_s, "energy": base.live_energy,
             "tighten": base.live_tighten, "sessionid": base.tiktok_sessionid,
             "idc": base.tiktok_idc,
             "buffer": base.live_buffer, "res": req.res or base.resolution,
             "zoom": base.auto_zoom if req.zoom is None else bool(req.zoom),
             "music": base.music if req.music is None else bool(req.music),
             "cta": base.cta_text if req.cta is None else str(req.cta),
             "clips": [], "rows": {}, "queue": queue.Queue(), "pending": 0,
             "rec": None, "rec_info": None, "state": {}}
    LIVE[lid] = entry
    while len(LIVE) > 12:
        LIVE.pop(next(iter(LIVE)))
    threading.Thread(target=_live_thread, args=(entry,), daemon=True).start()
    log.info("live watch started: #%s for %s%s", ch,
             "as long as it takes" if until_stop else f"{minutes:.0f} min",
             " (auto-clipping each spike)" if entry["auto"] else "")
    return {"live_id": lid, "channel": ch, "platform": platform, "minutes": minutes,
            "until_stop": until_stop, "auto_clip": entry["auto"], "target": target,
            "pre": entry["pre"], "post": entry["post"]}


def _row_view(e: dict, row: dict) -> dict:
    out = {k: v for k, v in row.items() if k != "dir"}
    out["url"] = f"/api/live/{e['id']}/clip/{row['n']}" if row.get("file") else None
    if row["status"] == "rendering" and row.get("dir"):
        p = Path(row["dir"]) / "progress.json"
        try:
            out["stage"] = (load_json(p) or {}).get("message", "") if p.exists() else ""
        except Exception:
            out["stage"] = ""
    return out


@app.get("/api/live/{lid}/status")
def live_status(lid: str) -> dict:
    e = LIVE.get(lid)
    if not e:
        raise HTTPException(404, "Unknown live watch")
    # the last few chat lines we saw, oldest first — the live panel shows them, and
    # they are the only chat view TikTok gets (no embed, no official feed)
    chat: list[dict] = []
    bins = (e.get("state") or {}).get("bins") or {}
    for idx in sorted(bins, reverse=True):
        for tx in bins[idx][2]:
            chat.append({"t": round(idx * 2.0, 1), "text": tx})
            if len(chat) >= 60:
                break
        if len(chat) >= 60:
            break
    chat.reverse()
    return {"channel": e["channel"], "status": e["status"], "elapsed": e["elapsed"],
            "msgs": e["msgs"], "spikes": e["spikes"], "error": e["error"],
            "chat": chat, "chat_error": e.get("chat_error", ""),
            "path": e["path"], "minutes": e["minutes"], "until_stop": e["until_stop"],
            "auto": e["auto"], "pre": e["pre"], "post": e["post"],
            "rec": e.get("rec_info"), "pending": e["pending"],
            "clips": [_row_view(e, r) for r in e["clips"]]}


@app.get("/api/live/{lid}/clip/{n}")
def live_clip(lid: str, n: int) -> FileResponse:
    e = LIVE.get(lid)
    if not e:
        raise HTTPException(404, "Unknown live watch")
    row = next((c for c in e["clips"] if c["n"] == n), None)
    f = Path(row["file"]) if row and row.get("file") else None
    if not f or not f.exists():
        raise HTTPException(404, "That clip is not ready yet")
    return FileResponse(f, media_type="video/mp4")


class ClipNow(BaseModel):
    pre: float | None = None
    post: float | None = None


@app.post("/api/live/{lid}/clip-now")
def live_clip_now(lid: str, req: ClipNow) -> dict:
    """Cut the moment that just happened. TikTok live has no chat spikes to wait
    for, so the operator presses this when the bit lands; the window runs pre
    seconds back and post seconds forward from the press."""
    e = LIVE.get(lid)
    if not e:
        raise HTTPException(404, "Unknown live watch")
    rec = e.get("rec")
    if rec is None:
        raise HTTPException(400, "That watch isn't recording, so there is no buffer to cut")
    now = rec.now()
    pre = float(req.pre if req.pre is not None else e["pre"])
    post = float(req.post if req.post is not None else e["post"])
    a, b = max(0.0, now - pre), now + post
    # _make_clip rebuilds the window from raw0/raw1 plus the pre/post roll, so the
    # press moment itself is what both ends of the clip are measured from
    spike = {"t0": a, "t1": b, "raw0": now, "raw1": now,
             "peak": 0.0, "msgs": 0, "hype": 0.0}
    row = {"n": len(e["clips"]) + 1, "t0": round(a, 1), "t1": round(b, 1),
           "raw0": round(now, 1), "raw1": round(now, 1), "peak": 0.0, "msgs": 0,
           "hype": 0.0, "status": "queued", "title": "", "hook": "", "score": None,
           "file": None, "error": None, "duration": None, "dir": None, "breakdown": None,
           "src": "press"}
    # a monotonic key: two presses in the same second must not share a slot
    key = (max(e["rows"], default=0) + 1) if e["rows"] else 1
    e["rows"][key] = row
    e["clips"].append(row)
    e["queue"].put((key, spike))
    e["pending"] = e["queue"].qsize()
    log.info("live: manual clip %d queued (%s–%s)", row["n"], fmt_clock(a), fmt_clock(b))
    return {"ok": True, "n": row["n"], "t0": round(a, 1), "t1": round(b, 1)}


@app.get("/hls.js")
def hls_js() -> FileResponse:
    """The HLS player library, served from disk so the live buffer view works
    offline — nothing here reaches out to a CDN."""
    return FileResponse(STATIC / "hls.js", media_type="application/javascript")


@app.get("/app.css")
def app_css() -> FileResponse:
    """The UI design system — same offline rule as hls.js: served from disk."""
    return FileResponse(STATIC / "app.css", media_type="text/css")


@app.get("/app.js")
def app_js() -> FileResponse:
    return FileResponse(STATIC / "app.js", media_type="application/javascript")


@app.get("/fonts/{fname}")
def font_file(fname: str) -> FileResponse:
    """Self-hosted UI fonts (Inter var). Only .woff2 files from static/fonts —
    the name is checked so no path can escape that directory."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.woff2", fname):
        raise HTTPException(404, "Not found")
    return FileResponse(STATIC / "fonts" / fname, media_type="font/woff2")


@app.get("/api/live/{lid}/hls.m3u8")
def live_hls(lid: str) -> Response:
    """A live playlist over the recorder's own buffer: the last few finished
    segments, so the in-app view shows exactly what ClipSmith can clip — bytes
    already on this disk, no TikTok signature involved."""
    e = LIVE.get(lid)
    rec = e.get("rec") if e else None
    segs: list[dict] = []
    if rec:
        with rec.lock:
            segs = list(rec.segs)
    keep = segs[-8:]
    seq = int(re.match(r"s(\d+)", Path(keep[0]["path"]).name).group(1)) if keep else 0
    durs = [max(0.5, float(s["end"]) - float(s["start"])) for s in keep]
    # the segmenter cuts on keyframes, so a segment can run past 10 s — EXTINF must
    # never exceed TARGETDURATION or hls.js stalls the playlist outright
    mx = max(durs) if durs else 10.0
    target = max(10, int(mx) + (1 if mx > int(mx) else 0))
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{target}",
             f"#EXT-X-MEDIA-SEQUENCE:{seq}"]
    for s, d in zip(keep, durs):
        lines.append(f"#EXTINF:{d:.3f},")
        lines.append(f"/api/live/{lid}/seg/{Path(s['path']).name}")
    return Response("\n".join(lines) + "\n", media_type="application/vnd.apple.mpegurl",
                    headers={"Cache-Control": "no-cache"})


@app.get("/api/live/{lid}/seg/{name}")
def live_seg(lid: str, name: str) -> FileResponse:
    e = LIVE.get(lid)
    rec = e.get("rec") if e else None
    if not rec or not re.fullmatch(r"s\d{6}\.ts", name):
        raise HTTPException(404, "No such segment")
    f = rec.segdir / name
    if not f.exists():
        raise HTTPException(404, "That segment rolled out of the buffer")
    return FileResponse(f, media_type="video/mp2t")


@app.get("/api/live/{lid}/zip")
def live_zip(lid: str) -> FileResponse:
    """Every clip from this live session in one download."""
    e = LIVE.get(lid)
    if not e:
        raise HTTPException(404, "Unknown live watch")
    files = [Path(c["file"]) for c in e["clips"] if c.get("file") and Path(c["file"]).exists()]
    if not files:
        raise HTTPException(409, "No finished clips to download yet")
    out = Path(e["dir"]) / f"{e['channel']}-clips.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for f in files:
            z.write(f, f"{e['channel']}-{f.parent.parent.name}-{f.name}")
    return FileResponse(out, media_type="application/zip", filename=out.name)


@app.post("/api/live/{lid}/stop")
def live_stop(lid: str) -> dict:
    e = LIVE.get(lid)
    if not e:
        raise HTTPException(404, "Unknown live watch")
    e["stop"] = True
    return {"ok": True}


# ---------------------------------------------------------------- campaigns


@app.get("/api/campaigns")
def campaigns_board(board: str = "gaming", refresh: int = 0) -> dict:
    """The free ranked Content Rewards board for a niche."""
    try:
        return campaigns_mod.board(board, load_config().work_dir, bool(refresh))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(502, f"could not read that board: {str(exc)[:160]}")


@app.get("/api/campaigns/brief")
def campaign_brief(url: str, refresh: int = 0) -> dict:
    """One campaign's public brief: rates per platform, budget, and the rules it's
    approved against (length, captions, what must be on screen)."""
    try:
        return campaigns_mod.brief(url, load_config().work_dir, bool(refresh))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(502, f"could not read that campaign: {str(exc)[:160]}")


class RulesRequest(BaseModel):
    text: str


@app.post("/api/campaign/rules")
def campaign_rules(req: RulesRequest) -> dict:
    """A campaign's requirement text, turned into the settings a run should use and
    the list of things only a person can satisfy. The local model reads it when it is
    up; the wording itself is enough when it is not (see ``eligibility``)."""
    text = (req.text or "").strip()
    if len(text) < 12:
        raise HTTPException(400, "paste what the campaign requires first — a line or two is enough")
    return eligibility.resolve(text, load_config())


class DocRequest(BaseModel):
    url: str


@app.post("/api/campaign/doc")
def campaign_doc(req: DocRequest) -> dict:
    """The text of a shared Google Doc, so a campaign's rules can be read straight
    from the doc the brief lives in instead of being copied out by hand."""
    try:
        text = campaigns_mod.fetch_doc(req.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(502, f"could not read that doc: {str(exc)[:160]}")
    if len(text.strip()) < 12:
        raise HTTPException(400, "that doc came back empty")
    return {"text": text, "chars": len(text)}


# ---------------------------------------------------------------- youtube

def _host(request: Request) -> str:
    return request.headers.get("host") or "127.0.0.1:8080"


def _oauth_uri(request: Request, route: str, name: str = "") -> str:
    """The redirect a consent flow may come back to. ``route`` is the path segment
    the provider was registered with; ``name`` is only what the error calls them.

    Google, TikTok and Instagram only accept an http:// redirect on localhost, so
    a consent link built for the phone's address would be refused by them, and
    one built for localhost would land on the phone's own localhost. Connecting an
    account therefore stays a thing you do on the PC; the phone uses what is
    already connected.
    """
    if _peer(request) != "127.0.0.1":
        raise HTTPException(400, f"connect this from the PC — {name or route} only "
                                 "sends the consent redirect back to localhost, so "
                                 "the phone cannot finish the sign-in")
    return f"http://{_host(request)}/oauth/{route}"


@app.get("/api/youtube/status")
def yt_status(request: Request) -> dict:
    """Every channel we are connected to, and which one uploads go to right now."""
    cfg = load_config()
    st = youtube.connect_state(cfg, cfg.work_dir)
    st["redirect"] = f"http://{_host(request)}/oauth/youtube"
    return st


class YTTarget(BaseModel):
    channel_id: str


@app.post("/api/youtube/use")
def yt_use(req: YTTarget) -> dict:
    cfg = load_config()
    try:
        youtube.set_active(cfg.work_dir, req.channel_id)
    except youtube.YouTubeError as exc:
        raise HTTPException(404, str(exc))
    return {"ok": True, "active": req.channel_id}


@app.post("/api/youtube/forget")
def yt_forget(req: YTTarget) -> dict:
    cfg = load_config()
    try:
        gone = youtube.forget(cfg.work_dir, req.channel_id)
    except youtube.YouTubeError as exc:
        raise HTTPException(400, str(exc))
    log.info("disconnected 1 YouTube channel (%d left)", len(youtube.connections(cfg.work_dir)))
    return {"ok": True, "removed": gone}


@app.get("/api/youtube/connect")
def yt_connect(request: Request) -> dict:
    cfg = load_config()
    try:
        return {"url": youtube.auth_url(cfg, _oauth_uri(request, "youtube", "Google"))}
    except youtube.YouTubeError as exc:
        raise HTTPException(400, str(exc))


@app.get("/oauth/youtube", response_class=HTMLResponse)
def yt_callback(request: Request, code: str = "", error: str = "") -> str:
    cfg = load_config()
    if error or not code:
        body = f"<p>Google said: <b>{error or 'no code returned'}</b></p>"
    else:
        try:
            acc = youtube.exchange(code, cfg, _oauth_uri(request, "youtube", "Google"),
                                   cfg.work_dir)
            who = acc.get("channel_title") or "the channel you picked"
            extra = (" <span style='opacity:.7'>(it also sees "
                     + ", ".join(acc["also"]) + ")</span>") if acc.get("also") else ""
            n = len(youtube.connections(cfg.work_dir))
            body = (f"<p><b>Connected: {who}.</b> Uploads now go there.</p>"
                    + (f"<p>{n} channels are connected — switch between them in the bar at the "
                       "top of ClipSmith, or add another by picking a different channel when "
                       "Google asks.</p>" if n > 1 else "")
                    + f"<p>{who}{extra}</p>"
                    "<p>You can close this tab and go back to ClipSmith.</p>")
        except youtube.YouTubeError as exc:
            body = f"<p>Could not finish connecting: <b>{exc}</b></p>"
    return _oauth_page("YouTube", body)


class YTUpload(BaseModel):
    file: str                      # clip filename
    job_id: str | None = None      # one of these three, to say where the file lives
    live_id: str | None = None
    rel: str | None = None         # …or a library id (work-dir-relative path)
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    privacy: str | None = None
    channel_id: str | None = None    # which connected channel; blank = the active one


def _resolve_clip(job_id: str | None, live_id: str | None, name: str,
                  rel: str | None = None) -> Path:
    """Same lookup for every posting target: a clip file inside a job or a live run.

    ``rel`` — a library id, the work-dir-relative path of the clip — wins over
    both, so a clip can be posted straight from the Library even when its live
    session is no longer in memory (and without the clip_01.mp4-in-several-
    spikes ambiguity a bare filename has)."""
    if rel:
        try:
            return library.safe_path(load_config().work_dir, rel)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    safe = Path(name).name
    if safe != name or not safe.endswith(".mp4"):
        raise HTTPException(400, "Bad filename")
    if job_id:
        d = _job_dir(job_id)
        if not d:
            raise HTTPException(404, "Unknown job")
        f = d / "clips" / safe
    elif live_id:
        e = LIVE.get(live_id)
        if not e:
            raise HTTPException(404, "Unknown live watch")
        row = next((c for c in e["clips"] if c.get("file")
                    and Path(c["file"]).name == safe), None)
        f = Path(row["file"]) if row else None
    else:
        raise HTTPException(400, "Say which job or live session the clip belongs to")
    if not f or not f.exists():
        raise HTTPException(404, "Clip not found")
    return f


@app.post("/api/youtube/upload")
def yt_upload(req: YTUpload) -> dict:
    cfg = load_config()
    f = _resolve_clip(req.job_id, req.live_id, req.file, req.rel)

    try:
        out = youtube.upload(f, req.title or f.stem, req.description or "", req.tags or [],
                             cfg=cfg, work_dir=cfg.work_dir,
                             privacy=(req.privacy or cfg.yt_privacy),
                             category=cfg.yt_category, channel_id=req.channel_id)
    except youtube.YouTubeError as exc:
        raise HTTPException(502, str(exc))
    # `safe` is a local in _resolve_clip, not in here — this line used to raise a
    # NameError *after* a successful upload, which made the UI show an error for a
    # video that had actually gone out fine
    log.info("uploaded %s to YouTube → %s", f.name, out.get("url"))
    return {"ok": True, **out}


def _oauth_page(title: str, body: str) -> str:
    return ("<!doctype html><meta charset=utf-8><title>ClipSmith · " + title + "</title>"
            "<body style='font:16px system-ui;background:#111;color:#eee;"
            "display:grid;place-items:center;height:100vh;margin:0'>"
            "<div style='max-width:34rem'>"
            "<h2>🎬 ClipSmith</h2>" + body + "</div></body>")


# ---------------------------------------------------------------- tiktok

@app.get("/api/tiktok/status")
def tt_status(request: Request) -> dict:
    cfg = load_config()
    st = tiktok.connect_state(cfg, cfg.work_dir)
    st["redirect"] = f"http://{_host(request)}/oauth/tiktok"
    st["mode"] = cfg.tt_mode
    return st


@app.get("/api/tiktok/connect")
def tt_connect(request: Request) -> dict:
    cfg = load_config()
    uri = _oauth_uri(request, "tiktok", "TikTok")
    # TikTok refuses the sign-in over an exact-string mismatch on this, and says so
    # only on its own page in the other tab, so keep the string we sent in the log.
    log.info("TikTok consent link built for redirect_uri=%s", uri)
    try:
        return {"url": tiktok.auth_url(cfg, uri)}
    except tiktok.TikTokError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/tiktok/forget")
def tt_forget() -> dict:
    """Let go of the connected account so Connect can pick a different one."""
    cfg = load_config()
    gone = tiktok.forget(cfg.work_dir)
    log.info("TikTok disconnected" if gone else "TikTok: nothing was connected")
    return {"connected": False, "cleared": gone}


@app.get("/oauth/tiktok", response_class=HTMLResponse)
def tt_callback(request: Request, code: str = "", state: str = "", error: str = "",
                error_description: str = "") -> str:
    cfg = load_config()
    if error or not code:
        body = f"<p>TikTok said: <b>{error_description or error or 'no code returned'}</b></p>"
    else:
        try:
            tok = tiktok.exchange(code, cfg, _oauth_uri(request, "tiktok", "TikTok"),
                                  cfg.work_dir, state)
            who = tok.get("creator_username") or tok.get("open_id", "")
            body = ("<p><b>Connected"
                    + (f" as <b>@{who}</b>" if who else "") + ".</b> ClipSmith now posts "
                    "to that account — this tab can close.</p>"
                    "<p>While the app is unaudited TikTok forces a direct post to "
                    "<b>private (only you)</b>; in draft mode the clip waits in your "
                    "inbox instead and you choose the audience there.</p>")
        except tiktok.TikTokError as exc:
            body = (f"<p>Could not finish connecting: <b>{exc}</b></p>"
                    "<p>If this tab has been sitting open, it is stale: close it and "
                    "click <b>Connect TikTok</b> in ClipSmith again.</p>")
    return _oauth_page("TikTok", body)


class SocialPost(BaseModel):
    file: str                      # clip filename
    job_id: str | None = None      # one of these three, to say where the file lives
    live_id: str | None = None
    rel: str | None = None         # …or a library id (work-dir-relative path)
    caption: str | None = None


@app.post("/api/tiktok/post")
def tt_post(req: SocialPost) -> dict:
    cfg = load_config()
    f = _resolve_clip(req.job_id, req.live_id, req.file, req.rel)
    try:
        out = tiktok.post(f, req.caption or f.stem, cfg=cfg, work_dir=cfg.work_dir)
    except tiktok.TikTokError as exc:
        raise HTTPException(502, str(exc))
    log.info("posted %s to TikTok → %s (%s)", f.name, out.get("status"), out.get("privacy"))
    return {"ok": True, **out}


# ---------------------------------------------------------------- instagram

@app.get("/api/instagram/status")
def ig_status(request: Request) -> dict:
    cfg = load_config()
    st = instagram.connect_state(cfg, cfg.work_dir)
    st["redirect"] = f"http://{_host(request)}/oauth/instagram"
    st["upload"] = cfg.ig_upload
    return st


@app.get("/api/instagram/connect")
def ig_connect(request: Request) -> dict:
    cfg = load_config()
    try:
        return {"url": instagram.auth_url(cfg, _oauth_uri(request, "instagram", "Instagram"))}
    except instagram.InstagramError as exc:
        raise HTTPException(400, str(exc))


@app.get("/oauth/instagram", response_class=HTMLResponse)
def ig_callback(request: Request, code: str = "", error: str = "",
                error_message: str = "") -> str:
    cfg = load_config()
    if error or not code:
        body = f"<p>Instagram said: <b>{error_message or error or 'no code returned'}</b></p>"
    else:
        try:
            tok = instagram.exchange(code, cfg, _oauth_uri(request, "instagram", "Instagram"),
                                     cfg.work_dir)
            who = tok.get("username") or tok.get("ig_user_id") or "—"
            kind = tok.get("account_type") or "unknown"
            body = (f"<p><b>Connected.</b> ClipSmith can now post Reels to <b>@{who}</b> "
                    f"({kind}).</p>")
            if kind and kind.lower() not in ("business", "media_creator", "creator"):
                body += ("<p><b>Heads up:</b> this is not a professional account, so "
                         "Instagram will refuse the post — switch to Business/Creator first.</p>")
            body += "<p>You can close this tab and go back to ClipSmith.</p>"
        except instagram.InstagramError as exc:
            body = f"<p>Could not finish connecting: <b>{exc}</b></p>"
    return _oauth_page("Instagram", body)


@app.post("/api/instagram/post")
def ig_post(req: SocialPost) -> dict:
    cfg = load_config()
    f = _resolve_clip(req.job_id, req.live_id, req.file, req.rel)
    try:
        out = instagram.post(f, req.caption or f.stem, cfg=cfg, work_dir=cfg.work_dir)
    except instagram.InstagramError as exc:
        raise HTTPException(502, str(exc))
    log.info("posted %s to Instagram → %s", f.name, out.get("permalink") or out.get("id"))
    return {"ok": True, **out}


# ── Drive inbox: drop a video in a folder from any machine, clip it here ──────

class DriveFolder(BaseModel):
    link: str


class DrivePull(BaseModel):
    file_id: str
    member: str = ""          # set when the file is a zip and this is one video inside it


@app.get("/api/drive/status")
def drive_status(request: Request) -> dict:
    cfg = load_config()
    st = drive.status(cfg, cfg.work_dir)
    st["redirect"] = f"http://{_host(request)}/oauth/drive"
    return st


@app.get("/api/drive/connect")
def drive_connect(request: Request) -> dict:
    cfg = load_config()
    try:
        uri = _oauth_uri(request, "drive", "Google")
        # logged because redirect_uri_mismatch is decided by an exact string match,
        # and the one thing you need to read off is what this browser actually asked for
        log.info("Drive consent link built for redirect_uri=%s", uri)
        return {"url": drive.auth_url(cfg, uri)}
    except drive.DriveError as exc:
        raise HTTPException(400, str(exc))


@app.get("/oauth/drive", response_class=HTMLResponse)
def drive_callback(request: Request, code: str = "", error: str = "",
                   error_description: str = "") -> str:
    cfg = load_config()
    if error or not code:
        body = f"<p>Google said: <b>{error_description or error or 'no code returned'}</b></p>"
    else:
        try:
            tok = drive.exchange(code, cfg, _oauth_uri(request, "drive", "Google"), cfg.work_dir)
            who = f" as <b>{tok['user']}</b>" if tok.get("user") else ""
            body = (f"<p><b>Connected.</b> ClipSmith can now read whichever Drive folder you "
                    f"point it at{who}.</p>"
                    "<p>That connection is read-only — ClipSmith can list the folder and "
                    "download a file from it, never delete, move or change anything.</p>"
                    "<p>You can close this tab and go back to ClipSmith.</p>")
        except drive.DriveError as exc:
            body = f"<p>Could not finish connecting: <b>{exc}</b></p>"
    return _oauth_page("Google Drive", body)


@app.post("/api/drive/forget")
def drive_forget() -> dict:
    cfg = load_config()
    drive.forget(cfg.work_dir)
    log.info("Google Drive disconnected")
    return {"connected": False}


@app.post("/api/drive/folder")
def drive_folder(req: DriveFolder) -> dict:
    cfg = load_config()
    if not drive.status(cfg, cfg.work_dir)["connected"]:
        raise HTTPException(400, "connect Google Drive first — the folder is looked up "
                                 "through that connection")
    fid = drive.set_folder(cfg.work_dir, req.link)
    if not fid:
        raise HTTPException(400, "that does not look like a Drive folder link")
    name = drive.folder_title(cfg, cfg.work_dir, fid)
    if not name:
        raise HTTPException(400, "ClipSmith cannot see a folder with that link — check it is "
                                 "in the Google account you just connected")
    log.info("Drive inbox is now %r (%s)", name, fid)
    return {"folder": fid, "folder_name": name}


@app.get("/api/drive/files")
def drive_files() -> dict:
    cfg = load_config()
    try:
        return {"files": drive.list_files(cfg, cfg.work_dir)}
    except drive.DriveError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/drive/folders")
def drive_folders() -> dict:
    """Folder names to pick from, so choosing the inbox does not need a link
    copied on the other machine. Names and ids — nothing inside them."""
    cfg = load_config()
    try:
        return {"folders": drive.list_folders(cfg, cfg.work_dir)}
    except drive.DriveError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/drive/zip/{fid}")
def drive_zip(fid: str) -> dict:
    """What is inside a zip that is sitting in the inbox. Read off the archive's
    own index, which lives in its last few kilobytes, so this costs 256 KB of a
    1 GB file rather than the whole download."""
    cfg = load_config()
    try:
        row = next((r for r in drive.list_files(cfg, cfg.work_dir) if r["id"] == fid.strip()), None)
        if not row:
            raise drive.DriveError("that file is not in the inbox folder")
        return {"name": row["name"],
                "members": drive.zip_index(cfg, cfg.work_dir, row["id"], row["size"])}
    except drive.DriveError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/drive/pull")
def drive_pull(req: DrivePull) -> dict:
    """Bring one file down into work/drive on a background thread — a 2 GB
    recording is not something to hold an HTTP request open for. With ``member``
    set the file is a zip, and only that one video inside it is fetched."""
    cfg = load_config()
    fid = req.file_id.strip()
    member = (req.member or "").strip()
    if not fid:
        raise HTTPException(400, "no file asked for")
    with _LOCK:
        for pid, p in PULLS.items():
            if (p["file_id"] == fid and p.get("member", "") == member
                    and p["status"] == "downloading"):
                return {"pull_id": pid, **p}          # already on its way
        pid = uuid.uuid4().hex[:10]
        PULLS[pid] = {"file_id": fid, "member": member, "status": "downloading",
                      "pct": 0.0, "name": "", "path": "", "error": ""}
        for old in [k for k, v in list(PULLS.items())
                    if v["status"] != "downloading" and k != pid][:20]:
            PULLS.pop(old, None)

    def go():
        try:
            # re-listing here is what makes the pull safe: only a file that is
            # actually sitting in the chosen inbox folder can be fetched
            row = next((r for r in drive.list_files(cfg, cfg.work_dir) if r["id"] == fid), None)
            if not row:
                raise drive.DriveError("that file is not in the inbox folder anymore")
            name = Path(member or row["name"]).name
            dest = (cfg.work_dir / "drive" /
                    f"{slugify(Path(name).stem)[:60]}{Path(name).suffix.lower() or '.mp4'}")
            want = row["size"]
            if member:
                want = next((m["size"] for m in drive.zip_index(cfg, cfg.work_dir, fid, row["size"])
                             if m["name"] == member), 0)

            if dest.exists() and want and dest.stat().st_size == want:
                with _LOCK:                       # already here — don't pull 2 GB twice
                    PULLS[pid].update(status="done", pct=1.0, name=name, path=str(dest))
                return

            def prog(done: int, total: int) -> None:
                with _LOCK:
                    PULLS[pid].update(pct=(done / total) if total else 0.0, name=name)

            if member:
                drive.zip_extract(cfg, cfg.work_dir, fid, row["size"], member, dest, progress=prog)
            else:
                drive.download(cfg, cfg.work_dir, fid, dest, progress=prog)
            with _LOCK:
                PULLS[pid].update(status="done", pct=1.0, name=name, path=str(dest))
        except Exception as exc:
            log.warning("Drive pull failed: %s", exc)
            with _LOCK:
                PULLS[pid].update(status="error", error=str(exc))

    threading.Thread(target=go, daemon=True).start()
    return {"pull_id": pid, **PULLS[pid]}


@app.get("/api/drive/pull/{pid}")
def drive_pull_status(pid: str) -> dict:
    with _LOCK:
        p = PULLS.get(pid)
        if not p:
            raise HTTPException(404, "Unknown download")
        return dict(p)


def launch(port: int = 8080, open_browser: bool = True, host: str | None = None,
           tailnet: bool | None = None) -> None:
    """Start the UI. By default it stays on this machine.

    ``tailnet`` (or ``CLIPSMITH_TAILNET=1``) binds every interface but answers only
    loopback and Tailscale addresses, so your phone reaches it over the encrypted
    tailnet while the Wi-Fi — and the Windows firewall — stay exactly as they are.
    """
    import uvicorn

    cfg = load_config()
    gate = cfg.tailnet_only if tailnet is None else tailnet
    bind = host or cfg.serve_host
    if gate and bind in ("127.0.0.1", "localhost"):
        bind = "0.0.0.0"          # nothing off this machine could arrive otherwise
    _GATE["on"] = gate

    url = f"http://127.0.0.1:{port}"
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    log.info("ClipSmith web UI → %s  (Ctrl+C to stop)", url)
    if gate:
        mine = [i for i in _local_v4() if _is_tailnet(i)]
        for ip in mine:
            log.info("from your phone (same Tailscale account) → http://%s:%s", ip, port)
        if not mine:
            log.info("tailnet-only is on, but this machine has no 100.x address yet — "
                     "sign in to Tailscale and restart, then that address is the phone URL")
    uvicorn.run(app, host=bind, port=port, log_level="warning")
