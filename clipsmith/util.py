"""Shared helpers: ffmpeg/ffprobe wrappers, JSON I/O, job dirs, logging."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("clipsmith")


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("faster_whisper").setLevel(logging.INFO)


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"`{name}` not found on PATH. Install it first (ffmpeg/ffprobe are required).")
    return path


def run_ffmpeg(args: list[str], desc: str = "ffmpeg", cwd: Path | None = None) -> None:
    """Run ffmpeg with argv (without the leading 'ffmpeg'). Raises on failure."""
    exe = require_tool("ffmpeg")
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y", *args]
    log.debug("%s: %s", desc, " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=str(cwd) if cwd else None)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip()[-1500:]
        raise RuntimeError(f"{desc} failed (exit {proc.returncode}):\n{tail}")


def ffprobe_json(path: Path) -> dict[str, Any]:
    exe = require_tool("ffprobe")
    proc = subprocess.run(
        [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {proc.stderr[-500:]}")
    return json.loads(proc.stdout)


def probe_video(path: Path) -> dict[str, Any]:
    """Return {duration, width, height, fps} for the first video stream."""
    info = ffprobe_json(path)
    duration = float(info.get("format", {}).get("duration", 0.0))
    vstreams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    if not vstreams:
        raise RuntimeError(f"No video stream in {path}")
    vs = vstreams[0]
    width, height = int(vs["width"]), int(vs["height"])
    fps = 30.0
    rate = vs.get("avg_frame_rate") or vs.get("r_frame_rate") or "30/1"
    try:
        num, den = rate.split("/")
        if float(den) > 0:
            fps = float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        pass
    if duration <= 0:
        duration = float(vs.get("duration", 0.0))
    return {"duration": duration, "width": width, "height": height, "fps": fps}


def extract_audio(video: Path, wav_out: Path, sr: int = 16000) -> Path:
    run_ffmpeg(
        ["-i", str(video), "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", str(wav_out)],
        desc="audio extract",
    )
    return wav_out


def fmt_ts(seconds: float) -> str:
    """Seconds -> HH:MM:SS.mmm (ffmpeg/ASS style)."""
    if seconds < 0:
        seconds = 0.0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def fmt_clock(seconds: float) -> str:
    """Seconds -> M:SS (or H:MM:SS past an hour), for display."""
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"


_TIME_RE = re.compile(r"\d+(\.\d+)?|\d{1,2}(:\d{1,2}){1,2}(\.\d+)?")


def parse_time(text: str) -> float:
    """'4800', '90.5', '1:30', '01:20:00' -> seconds. Raises ValueError otherwise."""
    text = (text or "").strip()
    if not _TIME_RE.fullmatch(text):
        raise ValueError(f"Can't read time {text!r} — use seconds (4800), MM:SS (80:00) or HH:MM:SS (1:20:00)")
    total = 0.0
    for part in text.split(":"):
        total = total * 60 + float(part)
    return total


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def slugify(text: str, max_len: int = 48) -> str:
    text = _SAFE.sub("-", text.strip()).strip("-")
    return text[:max_len] or "clip"


class Job:
    """A working directory for one source video run."""

    def __init__(self, root: Path, name: str) -> None:
        self.dir = root / name
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "clips").mkdir(exist_ok=True)
        self.source = self.dir / "source.mp4"
        self.audio = self.dir / "audio.wav"
        self.transcript = self.dir / "transcript.json"
        self.energy = self.dir / "energy.json"
        self.cuts = self.dir / "cuts.json"
        self.candidates = self.dir / "candidates.json"
        self.scores = self.dir / "scores.json"
        self.clips = self.dir / "clips.json"
        self.progress = self.dir / "progress.json"
        self.models = self.dir / "models"
        self.models.mkdir(exist_ok=True)

    def emit(self, stage: str, pct: float, message: str = "") -> None:
        """Persist a progress event so UI/CLI can poll it. Never moves backward
        (the chat-hype fetch runs in parallel with transcription and reports lower pcts)."""
        pct = max(0.0, min(1.0, pct))
        try:
            prev = load_json(self.progress)
            if pct < float(prev.get("pct", 0.0)):
                pct = float(prev.get("pct", 0.0))
        except Exception:
            pass
        save_json(self.progress, {
            "stage": stage,
            "pct": round(pct, 3),
            "message": message,
            "ts": time.time(),
        })
        log.info("[%3.0f%%] %s — %s", pct * 100, stage, message or stage)
