"""Stage 1: get the source video into the job dir (local copy or yt-dlp download)."""

from __future__ import annotations

import re
import time
from pathlib import Path

from .util import Job, extract_audio, fmt_clock, log, probe_video, run_ffmpeg, save_json, slugify

_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def is_url(src: str) -> bool:
    return bool(_URL_RE.match(src.strip()))


def _fmt_size(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def download_url(url: str, dest: Path, section: tuple[float, float | None] | None = None,
                 job: Job | None = None) -> bool:
    """Download with yt-dlp, preferring an existing mp4, else merging best streams to mp4.

    If `section` is given, ask yt-dlp for just that time range (works for HLS/Twitch and
    YouTube via ffmpeg). Reports live progress into job.progress. Returns True when the
    section request was used (caller verifies the resulting file length)."""
    import yt_dlp  # imported lazily: heavy-ish and only needed for URLs

    state = {"t": 0.0}

    def hook(d: dict) -> None:
        status = d.get("status")
        if status == "finished":
            if job:
                job.emit("download", 0.045, "download finished — finalizing file")
            return
        if status != "downloading" or job is None:
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        done = d.get("downloaded_bytes") or 0
        frac = min(1.0, done / total) if total else 0.0
        if total:
            log.info("download %.0f%%", frac * 100)
            msg = f"downloading source — {frac * 100:.0f}% ({_fmt_size(done)} of {_fmt_size(total)})"
        else:
            msg = f"downloading source — {_fmt_size(done)}"
        now = time.time()
        if now - state["t"] >= 1.0 or frac >= 1.0:
            state["t"] = now
            job.emit("download", 0.01 + 0.035 * frac, msg)

    def _opts(with_section: bool) -> dict:
        o = {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "merge_output_format": "mp4",
            "outtmpl": str(dest.with_suffix("")),
            "noplaylist": True,
            "progress_hooks": [hook],
            "quiet": True,
            "no_warnings": True,
        }
        if with_section and section is not None:
            # yt-dlp wants dicts; it formats end_time unconditionally, so an open
            # end must be inf (it treats inf as "to the end")
            o["download_ranges"] = lambda info, ydl: [{
                "start_time": section[0],
                "end_time": section[1] if section[1] is not None else float("inf"),
            }]
        return o

    def _pull(opts: dict) -> Path:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            requested = ydl.prepare_filename(info)
            if job is not None:
                # remember what the source actually is — the clip library sorts
                # by creator, and a Twitch VOD URL alone never says whose it is
                try:
                    save_json(job.dir / "source.json", {
                        "url": url,
                        "title": str(info.get("title") or ""),
                        "uploader": str(info.get("uploader") or info.get("channel") or ""),
                        "channel": str(info.get("channel") or info.get("uploader") or ""),
                    })
                except Exception:
                    pass
        downloaded = Path(requested)
        if downloaded.suffix.lower() != ".mp4":
            merged = dest.with_suffix(".mp4")
            if merged.exists():
                downloaded = merged
        if downloaded != dest:
            if dest.exists():
                dest.unlink()
            downloaded.rename(dest)
        return dest

    if section is not None:
        try:
            _pull(_opts(True))
            dur = probe_video(dest)["duration"]  # raises if the file is broken/empty
            want = (section[1] - section[0]) if section[1] is not None else None
            if dur < 1.0 or (want is not None and dur < want * 0.5):
                raise RuntimeError(f"section came back as {dur:.1f}s, expected ~{want:.0f}s")
            return True
        except Exception as exc:
            log.warning("section download failed (%s) — falling back to the full video", str(exc)[:200])
            if job:
                job.emit("download", 0.01, "section download unsupported here — downloading full video")
    _pull(_opts(False))
    return False


def _trim_source(job: Job, cfg) -> None:
    """Cut job.source down to [trim_start, trim_end] so later stages only see that window.
    Stream-copy (no re-encode) when possible; falls back to a fast re-encode for
    codecs mp4 containers won't hold."""
    start = max(0.0, float(cfg.trim_start or 0.0))
    end = cfg.trim_end
    if start <= 0 and end is None:
        return
    if end is not None and float(end) <= start:
        raise ValueError(f"Trim range is empty: end ({fmt_clock(end)}) must be after start ({fmt_clock(start)})")
    trimmed = job.dir / "source_trim.mp4"
    head = ["-ss", f"{start:.3f}"] if start > 0 else []
    tail = ["-t", f"{float(end) - start:.3f}"] if end is not None else []
    job.emit("ingest", 0.02, f"trimming source to {fmt_clock(start)}–{fmt_clock(end) if end else 'end'}")
    try:
        run_ffmpeg([*head, "-i", str(job.source), *tail,
                    "-c", "copy", "-avoid_negative_ts", "make_zero", str(trimmed)], desc="trim (copy)")
    except RuntimeError:
        log.warning("stream-copy trim failed (codec/container mismatch) — re-encoding the range instead")
        job.emit("ingest", 0.02, "trim needs re-encode (source codec not mp4-friendly), this is slower")
        run_ffmpeg([*head, "-i", str(job.source), *tail,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k",
                    str(trimmed)], desc="trim (re-encode)")
    job.source.unlink()
    trimmed.rename(job.source)


def _prepend_prelude(job: Job, cfg) -> None:
    """Splice short window(s) ahead of the real source — a cold-open teaser that
    plays before the clip begins. One ffmpeg concat filter over the same input, so
    every segment stays frame-accurate and the codec stays uniform. Window times are
    read on the post-trim timeline."""
    wins = [[max(0.0, float(a)), float(b)] for a, b in (cfg.prelude or [])]
    wins = [w for w in wins if w[1] > w[0]][:6]
    if not wins:
        return
    job.emit("ingest", 0.02, f"splicing {len(wins)} teaser window(s) ahead of the source")
    parts = list(wins) + [[0.0, None]]          # the teasers, then the whole source
    fade = 0.7                                  # crossfade, so the teaser melts in, not jumps
    fc: list[str] = []
    for i, (a, b) in enumerate(parts):
        end = "" if b is None else f":end={b:.3f}"
        fc.append(f"[0:v]trim=start={a:.3f}{end},setpts=PTS-STARTPTS[v{i}]")
        fc.append(f"[0:a]atrim=start={a:.3f}{end},asetpts=PTS-STARTPTS[a{i}]")
    n = len(parts)
    if n == 2:
        off = max(0.0, (parts[0][1] - parts[0][0]) - fade)
        fc.append(f"[v0][v1]xfade=transition=fade:duration={fade}:offset={off:.3f}[v]")
        fc.append(f"[a0][a1]acrossfade=d={fade}[a]")
    else:
        vt = "".join(f"[v{i}]" for i in range(n - 1))
        at = "".join(f"[a{i}]" for i in range(n - 1))
        fc.append(f"{vt}concat=n={n - 1}:v=1:a=0[vt]")
        fc.append(f"{at}concat=n={n - 1}:v=0:a=1[at]")
        off = max(0.0, sum(b - a for a, b in parts[:-1]) - fade)
        fc.append(f"[vt][v{n - 1}]xfade=transition=fade:duration={fade}:offset={off:.3f}[v]")
        fc.append(f"[at][a{n - 1}]acrossfade=d={fade}[a]")
    composite = job.dir / "source_composite.mp4"
    run_ffmpeg(["-i", str(job.source), "-filter_complex", ";".join(fc),
                "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                "-c:a", "aac", "-b:a", "192k", str(composite)], desc="prelude splice")
    job.source.unlink()
    composite.rename(job.source)


def ingest(src: str, job: Job, cfg=None) -> dict:
    """Populate job.source + job.audio. Returns probe info."""
    section: tuple[float, float | None] | None = None
    if is_url(src):
        if cfg is not None:
            s = max(0.0, float(cfg.trim_start or 0.0))
            e = float(cfg.trim_end) if cfg.trim_end is not None else None
            if (s > 0 or e is not None) and (e is None or e > s):
                section = (s, e)
        job.emit("download", 0.01, "downloading source via yt-dlp"
                 + (f" — only {fmt_clock(section[0])}–{fmt_clock(section[1]) if section[1] else 'end'}"
                    if section else ""))
        download_url(src.strip(), job.source, section=section, job=job)
    else:
        p = Path(src).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"Input file not found: {p}")
        if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts"):
            job.emit("ingest", 0.01, f"copying {p.name}")
            if p != job.source:
                # hardlink is instant on same volume; fall back to copy
                try:
                    if job.source.exists():
                        job.source.unlink()
                    Path(job.source).hardlink_to(p) if hasattr(Path, "hardlink_to") else None
                    if not job.source.exists():
                        raise OSError("hardlink unavailable")
                except OSError:
                    import shutil

                    shutil.copy2(p, job.source)
            # same sidecar the URL branch writes — the library's creator label
            # for a local/Drive-inbox file is its name (Lacy_02-10-16_1350_bonus.mp4)
            save_json(job.dir / "source.json", {"path": str(p), "name": p.name})
        else:
            raise ValueError(f"Unsupported input: {p.suffix} ({p})")

    if cfg is not None:
        skip_trim = False
        if section is not None:
            # if yt-dlp honoured the section request the file already starts near 0 —
            # trimming it again by the original timestamps would cut everything away
            dur = probe_video(job.source)["duration"]
            span = (section[1] - section[0]) if section[1] is not None else dur
            if dur <= span + 240:
                skip_trim = True
                job.emit("ingest", 0.02, f"downloaded just your section ({fmt_clock(dur)})")
        if not skip_trim:
            _trim_source(job, cfg)
        if getattr(cfg, "prelude", None):
            _prepend_prelude(job, cfg)

    info = probe_video(job.source)
    log.info("source: %.0fx%.0f @ %.2f fps, %.1f min", info["width"], info["height"], info["fps"], info["duration"] / 60)
    job.emit("audio", 0.03, "extracting audio track")
    extract_audio(job.source, job.audio)
    return info


def make_job(work_dir: Path, src: str) -> Job:
    base = Path(src).stem if not is_url(src) else "web"
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{slugify(base)}"
    return Job(work_dir, name)
