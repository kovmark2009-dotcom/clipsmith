"""Orchestrator: runs every stage end-to-end and writes clips.json + report."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from . import __version__
from . import chat as chat_mod
from .candidates import build_candidates, detect_style
from .audio_energy import compute_energy
from .config import Config
from .editor import editor_pass
from .ingest import ingest, make_job
from .llm import LLM
from .metadata import generate_metadata
from .reframe import detect_facecam, plan_reframe, split_plan
from .render import render_clip
from .report import write_html_report
from .scenes import detect_scenes
from .score import score_candidates
from .transcribe import transcribe
from .util import Job, load_json, log, save_json


def _iou(a: dict, b: dict) -> float:
    inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    union = (a["end"] - a["start"]) + (b["end"] - b["start"]) - inter
    return inter / union if union > 0 else 0.0


def _select(candidates: list[dict], scores: dict, cfg: Config, style: str = "talking") -> list[dict]:
    by_id = {c["id"]: c for c in candidates}
    eligible: list[dict] = []
    for cid in scores["ranked_ids"]:
        cand = by_id.get(cid)
        if not cand:
            continue
        if scores["scores"][str(cid)]["total"] < cfg.score_threshold:
            continue
        if any(_iou(cand, kept) > 0.4 for kept in eligible):
            continue
        eligible.append(cand)
    if style != "gaming" or len(eligible) <= cfg.max_clips:
        return eligible[:cfg.max_clips]

    # Gaming: keep a MIX of hook types — some clips where the gameplay action is
    # the hook (chat spike / the play itself) and some where the streamer is
    # (reaction, bit). Alternating the two focus buckets stops every slot going
    # to whichever type the speech-driven scorer happened to favour.
    gp = [c for c in eligible if c.get("focus") == "gameplay"]
    st = [c for c in eligible if c.get("focus") != "gameplay"]
    if not gp or not st:
        return eligible[:cfg.max_clips]
    buckets = {"gp": gp, "st": st}
    idx = {"gp": 0, "st": 0}
    turn = "gp" if gp[0] is eligible[0] else "st"
    chosen: list[dict] = []
    while len(chosen) < cfg.max_clips:
        other = "st" if turn == "gp" else "gp"
        b = turn if idx[turn] < len(buckets[turn]) else other
        if idx[b] >= len(buckets[b]):
            break
        chosen.append(buckets[b][idx[b]])
        idx[b] += 1
        turn = other
    return chosen


def _chat_overlay(chat: dict | None, t0: float, t1: float,
                  max_lines: int = 7) -> list[list]:
    """Real VOD-chat messages inside [t0, t1] as [[abs_time, text], …] for the
    on-screen overlay. Only bins that are genuinely hot vs the stream's own chat
    baseline qualify — a flat-chat clip gets no overlay (never fake the hype)."""
    if not chat or not chat.get("texts"):
        return []
    bin_s, start = chat["bin"], chat["start"]
    msgs, hype, texts = chat["msgs"], chat["hype"], chat["texts"]
    heat = [m + 4.0 * h for m, h in zip(msgs, hype)]
    if not heat:
        return []
    p90 = sorted(heat)[max(0, int(0.9 * len(heat)) - 1)]
    thresh = max(p90, 5.0)
    i0 = max(0, int((t0 - start) / bin_s))
    i1 = min(len(msgs), int((t1 - start) / bin_s) + 1)
    hot = sorted(((heat[i], i) for i in range(i0, i1)
                  if texts[i] and heat[i] >= 0.6 * thresh), reverse=True)
    picked: list[tuple[float, str]] = []
    seen: set[str] = set()
    for _, i in hot[:4]:
        for txt in texts[i]:
            key = txt.lower()
            if key in seen:
                continue
            seen.add(key)
            picked.append((start + i * bin_s, txt))
            if len(picked) >= max_lines:
                break
        if len(picked) >= max_lines:
            break
    picked.sort(key=lambda p: p[0])
    return [[round(t, 2), txt] for t, txt in picked]


_UNSET = object()


def run_pipeline(src: str, cfg: Config | None = None, on_job=None, job: Job | None = None,
                 chat=_UNSET) -> tuple[Job, list[dict]]:
    """Run every stage on `src`. Pass `chat=` to supply the chat-heat feed yourself
    (live mode builds it from the messages it watched) instead of replaying VOD chat."""
    t_start = time.time()
    cfg = cfg or Config()
    if job is None:
        job = make_job(cfg.work_dir, src)
    log.info("ClipSmith %s — job dir: %s", __version__, job.dir)
    if on_job:
        on_job(job)

    info = ingest(src, job, cfg)

    # Twitch VOD chat is a strong "something happened" signal — fetch it in the
    # background while whisper transcribes (chat times are VOD-absolute, so we
    # fetch the trimmed window and rebase bins onto the post-trim timeline).
    chat_box: dict = {}

    def _fetch_chat():
        try:
            t0 = float(cfg.trim_start or 0.0)
            t1 = float(cfg.trim_end) if cfg.trim_end else t0 + chat_mod.MAX_MINUTES * 60
            data = chat_mod.fetch_hype(src, t0, t1, job=job)
            if data:
                data["start"] = 0.0  # bins are relative to t0 == post-trim time 0
                save_json(job.dir / "chat.json", data)
            chat_box["data"] = data
        except Exception as exc:  # pragma: no cover — network flakiness
            log.warning("chat hype fetch failed: %s", str(exc)[:160])
            chat_box["data"] = None

    chat_thread = None
    fetch_chat = chat is _UNSET
    if fetch_chat and chat_mod.vod_id(src):
        chat_thread = threading.Thread(target=_fetch_chat, daemon=True)
        chat_thread.start()

    transcript = transcribe(job, cfg)
    compute_energy(job)
    detect_scenes(job)

    if chat_thread:
        chat_thread.join()
    if fetch_chat:
        chat = chat_box.get("data")
    elif chat:
        save_json(job.dir / "chat.json", chat)

    style = cfg.style if cfg.style in ("gaming", "talking") else detect_style(transcript)
    if cfg.style == "auto":
        job.emit("candidates", 0.29, f"content style detected: {style}"
                 + (" + Twitch chat signal" if chat else ""))
    candidates = build_candidates(job, cfg, style=style, chat=chat)

    llm = LLM(cfg)
    scores = score_candidates(job, cfg, llm, style=style)

    all_words = [w for seg in transcript["segments"] for w in seg["words"]]
    selected_pool = candidates
    if cfg.editor:
        refined = editor_pass(job, cfg, llm, candidates, scores, all_words,
                              style=style, cuts=load_json(job.cuts) if job.cuts.exists() else [])
        if refined:
            selected_pool = refined
    selected = _select(selected_pool, scores, cfg, style=style)
    if not selected:
        raise RuntimeError("No clips selected — try lowering CLIPSMITH_SCORE_THRESHOLD or "
                           "check that the video contains speech.")
    log.info("selected %d clips: %s", len(selected),
             ", ".join(f"{scores['scores'][str(c['id'])]['total']}@{c['start']:.0f}s" for c in selected))

    job.emit("metadata", 0.62, "writing titles & hashtags")
    metas = generate_metadata(llm, [{"id": c["id"], "text": c["text"]} for c in selected])
    if cfg.hook_override:
        # a run can carry its own banner text — the title is written by hand, not by the model
        for m in metas.values():
            m["hook"] = cfg.hook_override
            m["hook_words"] = []
            m["hook_alts"] = []
        log.info("metadata: hook override applied to %d clip(s)", len(metas))

    # gather transcript words per clip (incl. the snapped pre/post-roll) — all_words from above
    clips: list[dict] = []
    for n, cand in enumerate(selected):
        s = scores["scores"][str(cand["id"])]
        meta = metas.get(cand["id"], {})
        words = [w for w in all_words if cand["start"] - 0.05 <= w["start"] <= cand["end"] + 0.05]
        speech = transcript.get("speech_segments")
        if cfg.caption_ranges is not None:
            # per-run override: subtitle exactly these windows of the source
            words = [w for w in words
                     if any(a - 0.05 <= w["start"] <= b + 0.05 for a, b in cfg.caption_ranges)]
            log.info("clip %d: captions limited to %d window(s) — %d words kept",
                     n + 1, len(cfg.caption_ranges), len(words))
        elif speech is not None:
            # standing rule: captions only where the voice gate heard a voice, so
            # background music and sung lyrics stay silent on screen
            kept = [w for w in words
                    if any(s["start"] - 0.2 <= w["start"] <= s["end"] + 0.2 for s in speech)]
            log.info("clip %d: %d of %d words kept — only where speech was detected",
                     n + 1, len(kept), len(words))
            words = kept
        clip = {
            "id": n,
            "src_id": cand["id"],
            "start": cand["start"],
            "end": cand["end"],
            "score": s["total"],
            "breakdown": {k: s[k] for k in ("hook", "flow", "value", "trend")},
            "reason": s["reason"],
            "highlight_words": s["highlight_words"],
            "title": meta.get("title") or f"Clip {n + 1}",
            "hook_text": meta.get("hook") or meta.get("title") or "",
            "hook_words": meta.get("hook_words") or [],
            "description": meta.get("description", ""),
            "hashtags": meta.get("hashtags", []),
            "text": cand["text"],
            "words": words,
            "chat_lines": _chat_overlay(chat, cand["start"], cand["end"]),
        }
        if clip["chat_lines"]:
            log.info("clip %d: chat overlay — %d messages", n + 1, len(clip["chat_lines"]))
        job.emit("render", 0.65 + 0.33 * n / max(1, len(selected)),
                 f"rendering clip {n + 1}/{len(selected)}")
        plan = None
        # Auto facecam→split: gaming content in default face mode, or a split
        # request with no boxes drawn — find the PIP and stack it over the game.
        want_auto = cfg.auto_facecam and (
            (style == "gaming" and cfg.reframe_mode == "face")
            or (cfg.reframe_mode == "split" and not (cfg.region and cfg.region2)))
        if want_auto:
            cam = detect_facecam(job.source, cand["start"], cand["end"],
                                 info["width"], info["height"], cfg.models_dir)
            if cam:
                plan = split_plan(cam, [0.0, 0.0, 1.0, 1.0], info["width"], info["height"])
                if plan:
                    clip["facecam"] = cam
                    log.info("clip %d: facecam auto-detected at %.2f,%.2f %.2fx%.2f — split layout",
                             n + 1, cam[0], cam[1], cam[2], cam[3])
        if plan is None:
            plan = plan_reframe(job.source, cand["start"], cand["end"],
                                info["width"], info["height"], cfg.models_dir,
                                mode=cfg.reframe_mode, region=cfg.region, fps=cfg.fps,
                                region2=cfg.region2)
        out = render_clip(job, cfg, clip, plan)
        clip["file"] = str(out)
        clip["reframe"] = plan["mode"]
        clip["plan"] = plan      # so a hook re-cut can re-render without re-framing
        clip.pop("words")        # keep clips.json lean
        clip.pop("chat_lines")
        clips.append(clip)

    result = {
        "source": src,
        "job_dir": str(job.dir),
        "language": transcript["language"],
        "video_duration": transcript["duration"],
        "trim_start": max(0.0, float(cfg.trim_start or 0.0)),
        "trim_end": cfg.trim_end,
        "model": cfg.model,
        "whisper_model": cfg.whisper_model,
        "style": style,
        "chat_signal": bool(chat),
        "elapsed_s": round(time.time() - t_start, 1),
        # the knobs the render used, so a hook re-cut re-renders identically
        # except for the banner
        "render_cfg": {"resolution": cfg.resolution, "cta_text": cfg.cta_text,
                       "music": cfg.music, "sfx": cfg.sfx, "auto_zoom": cfg.auto_zoom,
                       "progress_bar": cfg.progress_bar, "emojis": cfg.emojis,
                       "hook_plate": cfg.hook_plate, "crf": cfg.crf,
                       "wm_path": cfg.wm_path, "wm_pos": cfg.wm_pos,
                       "wm_scale": cfg.wm_scale, "wm_opacity": cfg.wm_opacity},
        "clips": clips,
    }
    save_json(job.clips, result)
    write_html_report(job, result)
    job.emit("done", 1.0, f"{len(clips)} clips in {result['elapsed_s']:.0f}s → {job.dir / 'clips'}")
    return job, clips
