"""The campaign's watermark: the picture a brief links to, fetched once and burned in.

The rules reader (``eligibility``) picks a watermark link and a corner out of the
campaign's wording; this module turns that link into a local file ffmpeg can read.
Downloads are cached by URL so a batch of clips does not re-fetch the same logo, and
anything that is not a picture ffmpeg can decode is refused here with a reason
rather than failing halfway through a render.
"""

from __future__ import annotations

import hashlib
import re
import urllib.request
from pathlib import Path

MAX_BYTES = 8 * 1024 * 1024

POSITIONS = ("top_left", "top_center", "top_right", "center",
             "bottom_left", "bottom_center", "bottom_right")


class WatermarkError(ValueError):
    """A link that cannot become an overlay image, with the reason in the message."""


def normalize_pos(pos: str) -> str:
    """Any spelling of a corner to the one name the filter graph speaks."""
    p = re.sub(r"[\s\-]+", "_", (pos or "").strip().lower())
    return p if p in POSITIONS else "bottom_right"


def fetch(url: str, work_dir: Path) -> Path:
    """The watermark image on disk. Raises WatermarkError with a usable reason."""
    url = (url or "").strip()
    if not url:
        raise WatermarkError("no watermark link was given")
    if not url.startswith(("http://", "https://")):
        raise WatermarkError(f"the watermark link has to be an http(s) link: {url[:80]}")
    if url.lower().split("?")[0].endswith(".svg"):
        raise WatermarkError("ffmpeg cannot burn in an SVG logo — export it as PNG and link that")
    cache = Path(work_dir) / "watermarks"
    cache.mkdir(parents=True, exist_ok=True)
    m = re.search(r"\.(png|jpe?g|webp|gif|bmp|tiff?)\b", url.lower())
    path = cache / (hashlib.sha1(url.encode()).hexdigest()[:16] + ("." + m.group(1) if m else ".png"))
    if path.exists() and _readable(path):
        return path
    req = urllib.request.Request(url, headers={"User-Agent": "ClipSmith/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=30, context=_ssl_context()) as resp:
            data = resp.read(MAX_BYTES + 1)
    except Exception as exc:
        raise WatermarkError(f"could not download the watermark: {str(exc)[:120]}") from exc
    if len(data) > MAX_BYTES:
        raise WatermarkError("that watermark link is over 8 MB — link a smaller image")
    path.write_bytes(data)
    if not _readable(path):
        path.unlink(missing_ok=True)
        raise WatermarkError("that link is not a picture ffmpeg can read (PNG, JPEG, WebP, GIF…) — "
                             "check the link opens an image")
    return path


def _ssl_context():
    """A verified TLS context with a real CA bundle. Windows Python often has no
    system store it can read, which turns every download into a certificate error;
    certifi (already installed with the openai client) is the bundle to use there."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _readable(path: Path) -> bool:
    """Can a decoder actually open it? cv2 is already a dependency and agrees with
    ffmpeg on every format used here (GIF included, first frame in both)."""
    try:
        import cv2
        img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        return img is not None and img.size > 0
    except Exception:
        return False


def overlay_xy(pos: str, margin: int) -> tuple[str, str]:
    """The overlay x/y expressions for a corner of the frame. ``w``/``h`` are the
    scaled watermark's size and ``W``/``H`` the clip's, as ffmpeg spells them."""
    mid = "(W-w)/2"
    if pos == "top_left":
        return str(margin), str(margin)
    if pos == "top_center":
        return mid, str(margin)
    if pos == "top_right":
        return f"W-w-{margin}", str(margin)
    if pos == "center":
        return mid, "(H-h)/2"
    if pos == "bottom_left":
        return str(margin), f"H-h-{margin}"
    if pos == "bottom_center":
        return mid, f"H-h-{margin}"
    return f"W-w-{margin}", f"H-h-{margin}"