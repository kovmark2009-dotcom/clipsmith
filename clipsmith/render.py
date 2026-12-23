"""Stage 10: cut + reframe + burn captions in a single ffmpeg pass per clip.

On top of the crop/reframe + ASS burn-in this pass also lays on the engagement
layer: a slow cinematic push-in on the subject (#4), a bottom progress bar (#5)
and an auto background-music bed + whoosh/impact sound effects (#14). Every one
of those is independently switchable and each degrades gracefully — if a fancy
filtergraph fails we re-run with it stripped out, so a clip always renders.
"""

from __future__ import annotations

import shutil
import statistics
from pathlib import Path

from .captions import build_ass
from .config import Config
from .util import Job, ffprobe_json, log, run_ffmpeg
from .watermark import overlay_xy

FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
ASS_FONTS = ":fontsdir=."  # libass picks up Rubik-Bold.ttf copied into the job dir

_PUSH = 0.10  # #4: total push-in over the clip (10 % zoom)


def _write_sendcmd(path: Path, plan: dict, clip_start: float) -> None:
    """ffmpeg sendcmd script: step the crop-x option along the face path.

    sendcmd syntax: one command per line, terminated by ';':
    "<time> <filter> <arg> <value>;"
    """
    lines = []
    for t, x in plan["path"]:
        t_rel = max(0.0, t - clip_start)
        lines.append(f"{t_rel:.3f} crop x {x};")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _zoom_filter(cfg: Config, clip_dur: float) -> str | None:
    """#4 — a slow Ken-Burns push-in. Upscale 2× first so zoompan's integer
    x/y rounding stays sub-pixel (kills the classic zoompan micro-jitter), then
    zoompan ramps 1.0 → 1+PUSH across the clip and outputs the final size."""
    if not cfg.auto_zoom or clip_dur <= 1.0:
        return None
    frames = max(1, int(round(clip_dur * cfg.fps)))
    zexpr = f"1+{_PUSH}*on/{frames}"
    # resample to cfg.fps FIRST so zoompan's d=1 frame count matches the clip
    # length (a 60 fps source would otherwise double the duration at 30 fps)
    return (f"fps={cfg.fps},scale=iw*2:ih*2:flags=lanczos,"
            f"zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d=1:s={cfg.out_width}x{cfg.out_height}:fps={cfg.fps},setsar=1")


def _tail(cfg: Config, ass_name: str, clip_dur: float, zoom: bool) -> str:
    """Everything after the crop/scale: push-in → caption burn → progress bar."""
    parts = []
    zf = _zoom_filter(cfg, clip_dur) if zoom else None
    if zf:
        parts.append(zf)
    parts.append(f"ass={ass_name}{ASS_FONTS}")
    if cfg.progress_bar and clip_dur > 0.5:
        # #5 — a thin track + a red fill that grows left→right with playback time
        parts.append("drawbox=x=0:y=ih-16:w=iw:h=16:color=white@0.18:t=fill")
        parts.append(f"drawbox=x=0:y=ih-16:w='iw*t/{clip_dur:.3f}':h=16:"
                     f"color=0xFF2D2D@0.95:t=fill")
    return "," + ",".join(parts)


def _build_vf(cfg: Config, plan: dict, ass_name: str, cmd_name: str | None,
              clip_dur: float, zoom: bool = True) -> str:
    if plan["mode"] == "split":
        f, g = plan["face"], plan["game"]
        fw = cfg.out_width
        fh = cfg.out_height // 3 // 2 * 2                 # 640 for 1080x1920
        gh = cfg.out_height - fh                          # 1280
        base = (
            "split=2[fa][ga];"
            f"[fa]crop=w={f['crop_w']}:h={f['crop_h']}:x={f['x']}:y={f['y']},"
            f"scale={fw}:{fh}:force_original_aspect_ratio=increase:flags=lanczos,crop={fw}:{fh}[fp];"
            f"[ga]crop=w={g['crop_w']}:h={g['crop_h']}:x={g['x']}:y={g['y']},"
            f"scale={fw}:{gh}:force_original_aspect_ratio=increase:flags=lanczos,crop={fw}:{gh}[gp];"
            f"[fp][gp]vstack,setsar=1,"
            # hairline on the 1/3 seam so the facecam/gameplay boundary always reads,
            # even when the game footage has a dark sky at its top
            f"drawbox=x=0:y={fh - 2}:w=iw:h=5:color=white@0.30:t=fill"
        )
        return base + _tail(cfg, ass_name, clip_dur, zoom)
    parts = []
    if plan["mode"] == "follow" and cmd_name:
        parts.append(f"sendcmd=f={cmd_name}")
    parts.append(f"crop=w={plan['crop_w']}:h={plan['crop_h']}:x={plan['x']}:y={plan.get('y', 0)}")
    if (plan["crop_w"], plan["crop_h"]) != (cfg.out_width, cfg.out_height):
        parts.append(f"scale={cfg.out_width}:{cfg.out_height}:flags=lanczos")
    return ",".join(parts) + _tail(cfg, ass_name, clip_dur, zoom)


def _has_audio(job: Job) -> bool:
    try:
        info = ffprobe_json(job.source)
        return any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    except Exception:
        return False


def _audio_graph(cfg: Config, clip_dur: float, mode: str, pack: dict | None):
    """Build (extra_input_args, filter_complex, map_args) for a music/sfx mode.

    mode: "full" (music + sfx) | "music" | "sfx" | "plain". Returns None for
    "plain" so the caller keeps the simple -map 0:a:0 path."""
    if mode == "plain" or not pack:
        return None
    use_music = mode in ("full", "music")
    use_sfx = mode in ("full", "sfx")
    inputs: list[str] = []
    filters: list[str] = ["[0:a]aresample=48000,aformat=channel_layouts=stereo[a0]"]
    prev = "a0"
    n = 1
    if use_music:
        inputs += ["-stream_loop", "-1", "-i", str(pack["loop"])]
        fade_out = max(0.0, clip_dur - 1.2)
        filters.append(f"[{n}:a]aresample=48000,aformat=channel_layouts=stereo,"
                       f"volume=0.16,afade=t=in:d=0.8,afade=t=out:st={fade_out:.3f}:d=1.2[m]")
        filters.append(f"[{prev}][m]amix=inputs=2:duration=first:"
                       f"dropout_transition=0:normalize=0[mx{n}]")
        prev = f"mx{n}"
        n += 1
    if use_sfx:
        inputs += ["-i", str(pack["whoosh"]), "-i", str(pack["impact"])]
        # whoosh leads from t=0 and rises; the impact lands on the hook reveal (~0.32 s)
        filters.append(f"[{n}:a]volume=0.5[w]")
        filters.append(f"[{n + 1}:a]adelay=320|320,volume=0.7[im]")
        filters.append(f"[{prev}][w]amix=inputs=2:duration=first:"
                       f"dropout_transition=0:normalize=0[mw]")
        filters.append(f"[mw][im]amix=inputs=2:duration=first:"
                       f"dropout_transition=0:normalize=0[ms]")
        prev = "ms"
        n += 2
    # the sfx+music+voice sum can kiss 0 dBFS — a soft limiter keeps peaks clean
    filters.append(f"[{prev}]alimiter=level_in=1:level_out=1:limit=0.89:attack=5:release=80[out]")
    return inputs, ";".join(filters), ["-map", "[out]"]


def render_clip(job: Job, cfg: Config, clip: dict, plan: dict) -> Path:
    """Render one clip. `clip` needs: id, start, end, words, highlight_words."""
    idx = clip["id"]
    out = job.dir / "clips" / f"clip_{idx + 1:02d}.mp4"
    ass_name = f"cap_{idx + 1:02d}.ass"
    ass_path = job.dir / ass_name
    clip_dur = clip["end"] - clip["start"]
    ass_path.write_text(
        build_ass(clip["words"], clip["start"], clip.get("highlight_words", []), cfg.emojis,
                  hook_text=clip.get("hook_text"), clip_dur=clip_dur,
                  chat_lines=clip.get("chat_lines"), cta_text=cfg.cta_text,
                  split_mode=(plan["mode"] == "split"),
                  hook_plate=cfg.hook_plate, hook_words=clip.get("hook_words"),
                  hook_scale=getattr(cfg, "hook_scale_pct", 100) / 100.0,
                  hook_mv_override=getattr(cfg, "hook_margin_v", 0),
                  hook_end=(getattr(cfg, "hook_show_s", 0.0) or None),
                  hook_glow=getattr(cfg, "hook_glow", True)),
        encoding="utf-8",
    )
    # libass resolves styles by family name out of fontsdir, so every face the
    # ASS references has to be copied into the job dir
    for font in ("Rubik-Bold.ttf", "ArchivoBlack.ttf", "Montserrat-Black.ttf",
                 "Montserrat-ExtraBold.ttf", "Anton-Regular.ttf"):
        src = FONT_DIR / font
        if src.exists() and not (job.dir / font).exists():
            shutil.copy(src, job.dir / font)

    wm_path = Path(cfg.wm_path) if cfg.wm_path else None
    if wm_path and not wm_path.exists():
        log.warning("watermark %s is gone — rendering without it", cfg.wm_path)
        wm_path = None

    cmd_name = None
    if plan["mode"] == "follow":
        cmd_name = f"cmds_{idx + 1:02d}.json"
        _write_sendcmd(job.dir / cmd_name, plan, clip["start"])

    pack = None
    if (cfg.music or cfg.sfx) and _has_audio(job):
        try:
            from .musicgen import ensure_pack

            pack = ensure_pack()
        except Exception as exc:  # pragma: no cover — synthesis is best-effort
            log.warning("music/sfx pack unavailable (%s) — rendering without it", str(exc)[:120])
            pack = None

    audio_modes: list[str] = []
    if pack:
        if cfg.music and cfg.sfx:
            audio_modes.append("full")
        if cfg.music:
            audio_modes.append("music")
        if cfg.sfx:
            audio_modes.append("sfx")
    audio_modes.append("plain")

    def run(zoom: bool, mode: str) -> None:
        vf = _build_vf(cfg, plan, ass_name, cmd_name, clip_dur, zoom=zoom)
        args = ["-ss", f"{clip['start']:.3f}", "-to", f"{clip['end']:.3f}", "-i", "source.mp4"]
        graph = _audio_graph(cfg, clip_dur, mode, pack)
        if graph:
            extra_in, fc_audio, map_args = graph
        else:
            extra_in, fc_audio, map_args = [], None, ["-map", "0:a:0?"]
        if wm_path:
            # The watermark rides as its own input, so the whole chain has to live in
            # one filter_complex; the audio graph, when there is one, joins it.
            margin = max(8, round(cfg.out_width * 0.03))
            ww = max(24, round(cfg.out_width * cfg.wm_scale))
            x, y = overlay_xy(cfg.wm_pos, margin)
            fc = (f"[0:v]{vf}[basev];"
                  f"[{1 + extra_in.count('-i')}:v]scale=w={ww}:h=-2,format=rgba,"
                  f"colorchannelmixer=aa={cfg.wm_opacity:.2f}[wm];"
                  f"[basev][wm]overlay=x='{x}':y='{y}'[outv]")
            if fc_audio:
                fc += ";" + fc_audio
            # One frame, not -loop 1: an input that never EOFs keeps ffmpeg's loop
            # alive after the clip ends. A single frame plus overlay's default
            # eof_action=repeat holds the picture and ends with the main stream.
            args += extra_in + ["-i", str(wm_path)]
            args += ["-map", "[outv]", *map_args, "-filter_complex", fc]
        else:
            if graph:
                args += extra_in
                args += ["-map", "0:v:0", *map_args, "-filter_complex", fc_audio]
            else:
                args += ["-map", "0:v:0", "-map", "0:a:0?"]
            args += ["-vf", vf]
        args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(cfg.crf),
                 "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
                 "-movflags", "+faststart",
                 str(Path("clips") / out.name)]
        run_ffmpeg(args, desc=f"render clip {idx + 1} (zoom={zoom},audio={mode})", cwd=job.dir)

    zoom_opts = [True, False] if cfg.auto_zoom else [False]
    last_exc: Exception | None = None
    for zoom in zoom_opts:
        for mode in audio_modes:
            try:
                run(zoom, mode)
                log.info("rendered %s (%.0fs, mode=%s, zoom=%s, audio=%s)",
                         out.name, clip_dur, plan["mode"], zoom, mode)
                return out
            except RuntimeError as exc:
                last_exc = exc
                log.warning("render attempt (zoom=%s, audio=%s) failed: %s",
                            zoom, mode, str(exc)[:160])
                if wm_path:
                    # same promise as the rest of this graph: a clip always renders —
                    # lose the watermark before losing the clip
                    wm_path = None
                    log.warning("dropping the watermark overlay so the clip still renders")

    # last resort: static crop, plain audio, no engagement layer
    if plan["mode"] == "follow":
        plan = {**plan, "mode": "static",
                "x": int(statistics.median([x for _, x in plan["path"]] or [plan["x"]]))}
    run(False, "plain")
    log.info("rendered %s (%.0fs, mode=static fallback)", out.name, clip_dur)
    return out
