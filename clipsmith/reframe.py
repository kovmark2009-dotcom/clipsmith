"""Stage 8: 9:16 reframing — track the dominant face (or a user-drawn region).

Uses OpenCV YuNet (tiny ONNX face detector, CPU-friendly). For each clip we
sample frames at ~4 fps, keep the largest face, run the crop-x path through a
median filter + time-aware exponential smoothing + a max-pan-speed clamp (so
the crop glides instead of snapping), then choose:
  * "follow"  — face moves a lot; render.py drives ffmpeg crop via sendcmd
  * "static"  — face roughly steady; one crop x for the whole clip
  * "center"  — no reliable faces (or source already vertical); center crop
  * "region"  — user drew a box (e.g. the gameplay area); fixed crop, no faces
"""

from __future__ import annotations

import math
import statistics
import urllib.request
from pathlib import Path

from .util import log

YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/"
             "face_detection_yunet/face_detection_yunet_2023mar.onnx")
YUNET_FILE = "face_detection_yunet_2023mar.onnx"

_SAMPLE_FPS = 4.0
_DEADBAND = 0.03        # fraction of crop width — ignore wobble smaller than this
_FOLLOW_MIN_RANGE = 0.25  # face must sweep > this fraction of crop width to "follow"
_TAU = 0.9              # EMA time constant in seconds — bigger = lazier, smoother pan
_MAX_PAN = 0.30         # max pan speed as fraction of crop width per second


def ensure_yunet(models_dir: Path) -> Path:
    models_dir.mkdir(parents=True, exist_ok=True)
    path = models_dir / YUNET_FILE
    if not path.exists():
        log.info("downloading YuNet face model (~345 KB)…")
        tmp = path.with_suffix(".tmp")
        urllib.request.urlretrieve(YUNET_URL, tmp)
        tmp.rename(path)
    return path


def _detector(models_dir: Path):
    import cv2

    return cv2.FaceDetectorYN.create(
        str(ensure_yunet(models_dir)), "", (320, 320),
        score_threshold=0.6, nms_threshold=0.3, top_k=100,
    )


def face_path(video: Path, t0: float, t1: float, models_dir: Path) -> list[tuple[float, float, float]]:
    """Sampled (time, face_center_x, face_center_y) in source pixels for [t0, t1]."""
    import cv2
    import numpy as np  # noqa: F401  (cv2 needs numpy loaded)

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return []
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, round(src_fps / _SAMPLE_FPS))
    cap.set(cv2.CAP_PROP_POS_MSEC, t0 * 1000.0)

    det = _detector(models_dir)
    out: list[tuple[float, float, float]] = []
    n = 0
    try:
        while True:
            if not cap.grab():
                break
            n += 1
            if n % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if t > t1:
                break
            h, w = frame.shape[:2]
            small = cv2.resize(frame, (320, 320))
            det.setInputSize((320, 320))
            _, faces = det.detect(small)
            if faces is None or len(faces) == 0:
                continue
            best = max(faces, key=lambda f: float(f[2]) * float(f[3]))  # largest area
            cx = (float(best[0]) + float(best[2]) / 2.0) * (w / 320.0)
            cy = (float(best[1]) + float(best[3]) / 2.0) * (h / 320.0)
            out.append((round(t, 3), cx, cy))
    finally:
        cap.release()
    return out


_MOTION_W, _MOTION_H = 240, 135   # analysis resolution for motion tracking
_MOTION_MIN_COLS = 6              # ignore frames whose action blob is a speck


def action_path(video: Path, t0: float, t1: float) -> list[tuple[float, float, float]]:
    """Sampled (time, action-centre-x, action-centre-y) in source pixels.

    Where is the action? Frame-differencing at ~4 fps: the pixels that change
    between samples ARE the action (a fight, a car, a crowd reacting). We keep
    the dominant motion blob — columns/rows carrying at least half the peak
    energy — and take its energy-weighted centroid, so two separate scuffles
    don't average out to the empty middle between them. Same tuple shape as
    face_path, so compute_crop's median + EMA + pan-speed clamp smooths it the
    same way."""
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return []
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, round(src_fps / _SAMPLE_FPS))
    cap.set(cv2.CAP_PROP_POS_MSEC, t0 * 1000.0)

    out: list[tuple[float, float, float]] = []
    n = 0
    prev = None
    kern = np.ones((3, 3), np.uint8)
    colk = np.ones(9, np.float32)
    try:
        while True:
            if not cap.grab():
                break
            n += 1
            if n % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if t > t1:
                break
            h, w = frame.shape[:2]
            g = cv2.GaussianBlur(cv2.resize(frame, (_MOTION_W, _MOTION_H)), (5, 5), 0)
            g = cv2.cvtColor(g, cv2.COLOR_BGR2GRAY)
            if prev is not None:
                d = cv2.dilate(cv2.absdiff(g, prev), kern)
                m = cv2.threshold(d, 16, 255, cv2.THRESH_BINARY)[1]
                # smooth the column/row energy profiles (np.convolve keeps them 1-D,
                # which is what the centroid below indexes against)
                cols = np.convolve(m.sum(axis=0, dtype=np.float32), colk, mode="same")
                rows = np.convolve(m.sum(axis=1, dtype=np.float32), colk, mode="same")
                if cols.max() > 0 and (cols > 0.5 * cols.max()).sum() >= _MOTION_MIN_COLS:
                    cw = np.where(cols > 0.5 * cols.max(), cols, 0.0)
                    rw = np.where(rows > 0.5 * rows.max(), rows, 0.0)
                    cx = float((cw * np.arange(len(cw))).sum() / cw.sum()) / _MOTION_W * w
                    cy = float((rw * np.arange(len(rw))).sum() / rw.sum()) / _MOTION_H * h
                    out.append((round(t, 3), cx, cy))
            prev = g
    finally:
        cap.release()
    return out


_CAM_MIN_COVER = 0.5    # the cam face must be seen in at least this share of frames
_CAM_MIN_WOBBLE = 0.012  # below this the "face" is a frozen image (poster/logo) — the
                         # detector returns an identical box every frame only for stills
_CAM_MAX_WOBBLE = 0.07  # above this the face moves too much to be a fixed camera (gameplay)
_CAM_MAX_FACE_AREA = 0.012  # a PIP face is small; a full-frame subject's face is bigger
_DET_SIZE = (640, 384)  # detect at this size — small PIP faces vanish at 320


def face_boxes(video: Path, t0: float, t1: float, models_dir: Path,
               size: tuple[int, int] = _DET_SIZE
               ) -> list[list[tuple[float, float, float, float]]]:
    """Per sampled frame, every face box in source pixels — not just the largest."""
    import cv2

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return []
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, round(src_fps / _SAMPLE_FPS))
    cap.set(cv2.CAP_PROP_POS_MSEC, t0 * 1000.0)
    det = cv2.FaceDetectorYN.create(str(ensure_yunet(models_dir)), "", size,
                                    score_threshold=0.5, nms_threshold=0.3, top_k=100)
    out: list[list[tuple[float, float, float, float]]] = []
    n = 0
    try:
        while True:
            if not cap.grab():
                break
            n += 1
            if n % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            if cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0 > t1:
                break
            h, w = frame.shape[:2]
            sw, sh = size
            small = cv2.resize(frame, (sw, sh))
            det.setInputSize(size)
            _, faces = det.detect(small)
            boxes = []
            if faces is not None:
                for f in faces:
                    x0 = float(f[0]) * (w / sw)
                    y0 = float(f[1]) * (h / sh)
                    boxes.append((x0, y0, x0 + float(f[2]) * (w / sw),
                                  y0 + float(f[3]) * (h / sh)))
            out.append(boxes)
    finally:
        cap.release()
    return out


def detect_facecam(video: Path, t0: float, t1: float, src_w: int, src_h: int,
                   models_dir: Path) -> list[float] | None:
    """Auto-find the facecam PIP. Clips Kitty trains a YOLOv8 "webcam" detector for
    this; we approximate it from the geometry every PIP shares and full-frame
    footage doesn't: a SMALL face, TUCKED IN A CORNER, whose camera STAYS PUT
    (low wobble) yet is clearly LIVE (non-zero wobble — a frozen poster or logo
    returns an identical box every frame and is rejected). Faces are clustered
    across the window; the corner cluster that is stable-but-alive is the cam.
    Returns its head+shoulders box as [x, y, w, h] fractions, or None when there
    is no PIP (e.g. a full-frame IRL shot, or a scene with only game characters)."""
    frames = face_boxes(video, t0, t1, models_dir)
    n = len(frames)
    if n < 6:
        return None
    clusters: list[dict] = []
    for fi, boxes in enumerate(frames):
        for (x0, y0, x1, y1) in boxes:
            cx, cy, fw, fh = (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0
            hit = next((c for c in clusters
                        if abs(cx - c["mx"]) < 0.12 * src_w and abs(cy - c["my"]) < 0.12 * src_h),
                       None)
            if hit:
                hit["cx"].append(cx); hit["cy"].append(cy)
                hit["w"].append(fw); hit["h"].append(fh); hit["frames"].add(fi)
                hit["mx"] = statistics.median(hit["cx"]); hit["my"] = statistics.median(hit["cy"])
            else:
                clusters.append({"cx": [cx], "cy": [cy], "w": [fw], "h": [fh],
                                 "frames": {fi}, "mx": cx, "my": cy})
    best = None
    for c in clusters:
        if len(c["frames"]) < _CAM_MIN_COVER * n:
            continue
        wobble = max(statistics.pstdev(c["cx"]) / src_w, statistics.pstdev(c["cy"]) / src_h)
        if not (_CAM_MIN_WOBBLE <= wobble <= _CAM_MAX_WOBBLE):
            continue                                   # frozen (poster) or roaming (gameplay)
        mx = statistics.median(c["cx"]) / src_w
        my = statistics.median(c["cy"]) / src_h
        if not ((mx < 0.22 or mx > 0.78) and (my < 0.28 or my > 0.72)):
            continue                                   # PIPs hug a corner, not the mid-frame
        face_area = (statistics.median(c["w"]) / src_w) * (statistics.median(c["h"]) / src_h)
        if face_area > _CAM_MAX_FACE_AREA:
            continue                                   # too big — that's the main subject
        area = statistics.median(c["w"]) * statistics.median(c["h"])
        if best is None or area > best["area"]:
            best = {"cx": statistics.median(c["cx"]), "cy": statistics.median(c["cy"]),
                    "fw": statistics.median(c["w"]), "fh": statistics.median(c["h"]), "area": area}
    if best is None:
        return None
    fw, fh = best["fw"], best["fh"]
    cx, cy = best["cx"], best["cy"]
    # A facecam PIP hugs a frame corner, so anchor the panel to the NEAREST edges and
    # grow it just enough to cover the face with headroom + shoulders (capped to a
    # typical webcam size). A face-centred box slices the streamer off when the PIP is
    # in the corner — anchoring to the corner keeps him fully in frame and sharp.
    def _span(c: float, f: float, dim: int) -> tuple[float, float]:
        cap = 0.30 * dim
        if c < dim / 2.0:
            lo, hi = 0.0, min(c + f * 1.9, cap)
            hi = max(hi, c + f * 0.7)                  # never let the cap cut the face
        else:
            hi, lo = float(dim), max(c - f * 1.9, dim - cap)
            lo = min(lo, c - f * 0.7)
        return lo, hi
    x0, x1 = _span(cx, fw, src_w)
    y0, y1 = _span(cy, fh, src_h)
    w, h = x1 - x0, y1 - y0
    if w < 0.05 * src_w or h < 0.05 * src_h:
        return None                                    # degenerate — not a usable panel
    return [round(x0 / src_w, 4), round(y0 / src_h, 4), round(w / src_w, 4), round(h / src_h, 4)]


def _median(vals: list[float], k: int = 5) -> list[float]:
    """Centred median filter — kills single-sample face-detection spikes."""
    half = k // 2
    return [statistics.median(vals[max(0, i - half):i + half + 1]) for i in range(len(vals))]


def _dense(path: list[tuple[float, float]], fps: float) -> list[tuple[float, int]]:
    """Linearly resample an (t, x) path onto a per-frame grid for butter-smooth sendcmd."""
    if len(path) < 2:
        return [(t, int(round(x))) for t, x in path]
    t0, t1 = path[0][0], path[-1][0]
    out, i = [], 0
    t = t0
    while t <= t1 + 1e-6:
        while i < len(path) - 2 and path[i + 1][0] < t:
            i += 1
        ta, xa = path[i]
        tb, xb = path[min(i + 1, len(path) - 1)]
        f = 0.0 if tb <= ta else min(1.0, max(0.0, (t - ta) / (tb - ta)))
        out.append((round(t, 3), int(round(xa + (xb - xa) * f))))
        t += 1.0 / max(5.0, fps)
    return out


def compute_crop(samples: list[tuple[float, float, float]], src_w: int, src_h: int,
                 expected_samples: int, fps: float = 30.0) -> dict:
    """Turn face samples into a crop plan for a 9:16 window."""
    crop_w = min(src_w, (int(src_h * 9 / 16) // 2) * 2)
    crop_h = src_h
    base = {"crop_w": crop_w, "crop_h": crop_h, "y": 0}

    if crop_w >= src_w:  # source is already vertical (or square)
        return {**base, "mode": "center", "x": (src_w - crop_w) // 2, "path": []}
    if not samples or len(samples) < max(4, int(expected_samples * 0.2)):
        return {**base, "mode": "center", "x": (src_w - crop_w) // 2, "path": []}

    max_x = src_w - crop_w
    dead = _DEADBAND * crop_w
    cxs = _median([s[1] for s in samples])

    # time-aware exponential smoothing + hard cap on pan speed → glides, never snaps
    cur = min(max(cxs[0] - crop_w / 2.0, 0.0), max_x)
    path: list[tuple[float, float]] = [(samples[0][0], cur)]
    prev_t = samples[0][0]
    for (t, _cx, _cy), cx in zip(samples, cxs):
        dt = max(0.05, t - prev_t)
        prev_t = t
        target = min(max(cx - crop_w / 2.0, 0.0), max_x)
        if abs(target - cur) > dead:
            step = (target - cur) * (1.0 - math.exp(-dt / _TAU))
            cap = _MAX_PAN * crop_w * dt
            cur = min(max(cur + max(-cap, min(cap, step)), 0.0), max_x)
        path.append((t, cur))

    dense = _dense(path, fps)
    xs = [x for _, x in dense]
    rng = (max(xs) - min(xs)) / crop_w
    if rng < _FOLLOW_MIN_RANGE:
        return {**base, "mode": "static", "x": int(statistics.median(xs)), "path": dense}
    return {**base, "mode": "follow", "x": xs[0], "path": dense}


def region_plan(region: list[float], src_w: int, src_h: int) -> dict | None:
    """User-drawn box [x, y, w, h] (0..1 fractions) → largest centred 9:16 crop inside it."""
    try:
        x, y, w, h = (float(v) for v in region)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= x < 1.0 and 0.0 <= y < 1.0) or w < 0.05 or h < 0.05:
        return None
    bx, by = min(max(x, 0.0), 1.0) * src_w, min(max(y, 0.0), 1.0) * src_h
    bw, bh = min(w, 1.0 - bx / src_w) * src_w, min(h, 1.0 - by / src_h) * src_h
    ar = 9.0 / 16.0
    if bw / bh > ar:                      # box too wide → narrow it, keep centred
        bx += (bw - bh * ar) / 2.0
        bw = bh * ar
    else:                                 # too tall → shorten it
        by += (bh - bw / ar) / 2.0
        bh = bw / ar
    cw, ch = int(bw) // 2 * 2, int(bh) // 2 * 2
    if cw < 16 or ch < 16:
        return None
    cx = min(max(int(bx) // 2 * 2, 0), src_w - cw)
    cy = min(max(int(by) // 2 * 2, 0), src_h - ch)
    return {"crop_w": cw, "crop_h": ch, "mode": "region", "x": cx, "y": cy, "path": []}


def _box_rect(box: list[float], src_w: int, src_h: int) -> dict | None:
    """User box [x,y,w,h] fractions → even-aligned pixel rect, or None if invalid."""
    try:
        x, y, w, h = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= x < 1.0 and 0.0 <= y < 1.0) or w < 0.05 or h < 0.05:
        return None
    x0 = max(0, int(round(x * src_w)))
    y0 = max(0, int(round(y * src_h)))
    x1 = min(src_w, int(round((x + w) * src_w)))
    y1 = min(src_h, int(round((y + h) * src_h)))
    x0 -= x0 % 2
    y0 -= y0 % 2
    cw, ch = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2
    if cw < 32 or ch < 32:
        return None
    return {"crop_w": cw, "crop_h": ch, "x": x0, "y": y0}


def split_plan(face_box: list[float], game_box: list[float],
               src_w: int, src_h: int) -> dict | None:
    """Two user boxes → stacked layout: facecam cropped to the top third of the
    9:16 output, gameplay to the bottom two-thirds (both scale-to-cover in render)."""
    f = _box_rect(face_box, src_w, src_h)
    g = _box_rect(game_box, src_w, src_h)
    if not f or not g:
        return None
    return {"mode": "split", "face": f, "game": g,
            "crop_w": src_w, "crop_h": src_h, "x": 0, "y": 0, "path": []}


def plan_reframe(video: Path, t0: float, t1: float, src_w: int, src_h: int,
                 models_dir: Path, mode: str = "face", region: list[float] | None = None,
                 fps: float = 30.0, region2: list[float] | None = None) -> dict:
    if mode == "split" and region and region2:
        plan = split_plan(region, region2, src_w, src_h)
        if plan:
            log.info("reframe %.0f-%.0fs: mode=split face=%s game=%s",
                     t0, t1, plan["face"]["x"], plan["game"]["x"])
            return plan
        log.warning("invalid split boxes face=%r game=%r — falling back to face tracking",
                    region, region2)
    if mode == "region" and region:
        plan = region_plan(region, src_w, src_h)
        if plan:
            log.info("reframe %.0f-%.0fs: mode=region box=%s", t0, t1, plan["x"])
            return plan
        log.warning("invalid region %r — falling back to face tracking", region)
    expected = max(1, int((t1 - t0) * _SAMPLE_FPS))
    if mode == "action":
        samples = action_path(video, t0, t1)
        plan = compute_crop(samples, src_w, src_h, expected, fps=fps)
        log.info("reframe %.0f-%.0fs: mode=action→%s x=%s (%d motion samples)",
                 t0, t1, plan["mode"], plan["x"], len(samples))
        return plan
    samples = face_path(video, t0, t1, models_dir)
    plan = compute_crop(samples, src_w, src_h, expected, fps=fps)
    log.info("reframe %.0f-%.0fs: mode=%s x=%s (%d face samples)",
             t0, t1, plan["mode"], plan["x"], len(samples))
    return plan
