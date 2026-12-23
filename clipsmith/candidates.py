"""Stage 5: propose candidate clip windows from transcript pauses + audio energy.

This is the cheap recall stage: split the transcript at natural boundaries
(pauses / sentence ends), slide 20-75 s windows over the video, pre-score each
with content-style-aware signals (audio z-spikes vs the stream's own baseline,
speech rate, hype/hook vocabulary, laughter, Twitch chat velocity), snap edges
to scene cuts, and keep the top N for the (expensive) LLM ranking stage.
"""

from __future__ import annotations

import re

from .config import Config
from .util import Job, load_json, log, save_json

PAUSE_S = 0.4          # silence gap that counts as a natural boundary
OVERLAP = 0.25         # slide overlap between consecutive windows
SNAP_S = 1.5           # how close a scene cut must be to snap an edge
SENT_END = re.compile(r"[.!?…][\"'”’)\]]*$")

HOOK_WORDS = {
    "secret", "never", "always", "why", "how", "what", "who", "which", "stop",
    "mistake", "mistakes", "nobody", "everyone", "everybody", "truth", "lie",
    "lies", "realize", "realise", "finally", "insane", "crazy", "wild", "money",
    "million", "billion", "free", "best", "worst", "number", "rule", "rules",
    "warning", "avoid", "nobody tells", "most people", "the problem", "the real",
    "honest", "admit", "regret", "obsessed", "love", "hate", "scared", "afraid",
    "proof", "evidence", "changed", "change your", "believe", "question",
}

# gaming/stream hype vocabulary — what a clipped moment sounds like in a VOD
HYPE_GAMING = {
    "no way", "let's go", "lets go", "clutch", "1v", "one hp", "gg", "ggs", "ace",
    "insane", "unreal", "what the", "oh my god", "omg", "bro", "dude", "noooo",
    "are you kidding", "are you serious", "i can't believe", "i cant believe",
    "wait what", "did you see", "look at this", "let him cook", "get him",
    "cooked", "he's cooked", "skill issue", "tilted", "ranked", "rank up",
    "final kill", "last kill", "winner", "victory", "comeback", "comeback",
    "headshot", "sniped", "fumbled", "choked", "hype", "sick", "nuts", "wild",
    "stop", "shut up", "you're joking", "youre joking", "actual", "literally",
}
LAUGH_RE = re.compile(r"\b(ha){2,}\b|\b(lol|lmao|lmaooo+)\b|\b(laughs?|giggles?)\b", re.I)

GAMING_MARKERS = [
    "clutch", "ranked", "lobby", "squad", "spawn", "respawn", "loot", "headshot",
    "sniper", "sniped", "no scope", "1v", "hp", "ammo", "reload", "boss", "raid",
    "speedrun", "victory", "defeat", "killstreak", "kill streak", "final circle",
    "battle royale", "warzone", "fortnite", "valorant", "apex", "minecraft",
    "skill issue", "let him cook", "get him", "cooked", "pog", "nerf", "buffed",
    "carry", "diff", "tilted", "monka", "stream sniper", "sub goal", "raid party",
]
TALKING_MARKERS = [
    "episode", "guest", "interview", "podcast", "audience", "listener", "host",
    "our topic", "subscribe", "patreon", "sponsor", "newsletter", "chapter",
    "in this video", "research shows", "the study", "my career", "the business",
    "startup", "investing", "book i read", "i wrote",
]
NUM_RE = re.compile(r"\b\d[\d,.%]*\b|\b(one|two|three|five|ten|hundred|thousand|million|billion)\b", re.I)


def detect_style(transcript: dict) -> str:
    """Cheap transcript sniff: gaming stream vs talking content."""
    text = " ".join(seg["text"] for seg in transcript["segments"]).lower()
    g = 0
    for m in GAMING_MARKERS:
        if m in text:
            g += len(re.findall(r"\b" + re.escape(m), text))
    t = sum(text.count(m) for m in TALKING_MARKERS)
    style = "gaming" if g >= 8 and g > t else "talking"
    log.info("content style: %s (gaming markers %d, talking markers %d)", style, g, t)
    return style


def _flatten_words(transcript: dict) -> list[dict]:
    words: list[dict] = []
    for si, seg in enumerate(transcript["segments"]):
        for w in seg["words"]:
            words.append({**w, "gi": len(words), "seg": si})
    return words


def _split_indices(words: list[dict]) -> list[int]:
    """Word indices AFTER which a clip boundary is natural."""
    splits: list[int] = []
    for i in range(len(words) - 1):
        cur, nxt = words[i], words[i + 1]
        gap = nxt["start"] - cur["end"]
        if gap >= PAUSE_S or SENT_END.search(cur["word"]) or cur["seg"] != nxt["seg"]:
            splits.append(i)
    return splits


def _energy_in(energy: dict, t0: float, t1: float) -> tuple[float, float, float]:
    """(mean, peak, max z-score) of the audio energy inside [t0, t1]."""
    hop = energy["hop"]
    rms = energy["rms"]
    i0, i1 = int(t0 / hop), max(int(t0 / hop) + 1, int(t1 / hop))
    window = rms[i0:min(i1, len(rms))] or [0.0]
    mean = sum(window) / len(window)
    peak = sorted(window)[max(0, int(0.9 * len(window)) - 1)]
    zs = energy.get("z") or []
    zpeak = max(zs[i0:min(i1, len(zs))], default=0.0) if zs else 0.0
    return mean, peak, zpeak


def _chat_in(chat: dict | None, t0: float, t1: float) -> float:
    """Chat hype 0..1 inside [t0, t1]: message rate vs the window's own p90 + hype-word share."""
    if not chat:
        return 0.0
    bin_s, start, msgs = chat["bin"], chat["start"], chat["msgs"]
    i0 = max(0, int((t0 - start) / bin_s))
    i1 = min(len(msgs), int((t1 - start) / bin_s) + 1)
    if i1 <= i0:
        return 0.0
    sel_m = msgs[i0:i1]
    sel_h = chat["hype"][i0:i1]
    rate = sorted(msgs)[max(0, int(0.9 * len(msgs)) - 1)] / bin_s or 1.0
    rate_score = min(1.0, (sum(sel_m) / len(sel_m) / bin_s) / rate)
    hype_frac = sum(sel_h) / max(1, sum(sel_m))
    return 0.7 * rate_score + 0.3 * min(1.0, hype_frac * 3)


def _pre_score(text: str, energy: dict, t0: float, t1: float, style: str = "talking",
               chat: dict | None = None, n_words: int = 0) -> dict:
    mean, peak, zpeak = _energy_in(energy, t0, t1)
    dur = max(1.0, t1 - t0)
    rate = n_words / dur
    low = text.lower()
    out = {"energy_mean": round(mean, 3), "energy_peak": round(peak, 3),
           "energy_zpeak": round(zpeak, 2), "words_per_s": round(rate, 2)}

    if style == "gaming":
        hype_hits = sum(1 for hw in HYPE_GAMING if hw in low)
        laughs = len(LAUGH_RE.findall(low))
        excl = text.count("!")
        chat_h = _chat_in(chat, t0, t1)
        score = (
            0.26 * min(1.0, max(0.0, zpeak) / 3.0)      # shout/excitement spike vs own baseline
            + 0.16 * mean
            + 0.16 * min(1.0, max(0.0, rate - 2.0) / 2.5)  # fast commentary
            + min(0.16, 0.03 * hype_hits)
            + min(0.08, 0.04 * laughs)
            + min(0.06, 0.02 * excl)
            + 0.30 * chat_h                              # Twitch chat going wild = the trigger
        )
        # completion-rate sweet spot for gaming shorts is ~15-30 s (clypse/bytecap
        # analyses + all-time Twitch-native clip rankings skew 10-60 s): nudge the
        # ranking toward that band
        if 15.0 <= dur <= 32.0:
            score *= 1.06
        elif dur > 45.0:
            score *= 0.85
        # Which side carries the moment? Gameplay-action strength = chat going wild
        # + audio spike + action vocabulary; streamer strength = laughter, exclamations,
        # sustained fast commentary. Selection keeps a mix of both hook types.
        gp = (0.45 * chat_h
              + 0.30 * min(1.0, max(0.0, zpeak) / 3.0)
              + 0.25 * min(1.0, hype_hits / 3.0))
        st = (min(1.0, 0.55 * laughs + 0.25 * min(1.0, max(0.0, rate - 2.5) / 2.0))
              + 0.25 * min(1.0, excl / 5.0))
        out.update(hype_hits=hype_hits, laughs=laughs, chat_hype=round(chat_h, 2),
                   focus="gameplay" if gp >= st else "streamer",
                   focus_gp=round(gp, 2), focus_st=round(st, 2))
    else:
        first_words = " ".join(low.split()[:14])
        hook_hits = sum(1 for hw in HOOK_WORDS if hw in first_words)
        question = 1 if "?" in text else 0
        numbers = len(NUM_RE.findall(text))
        score = (
            0.33 * mean
            + 0.18 * peak
            + 0.15 * min(1.0, max(0.0, zpeak) / 3.0)
            + min(0.15, 0.03 * hook_hits)
            + 0.05 * question
            + min(0.05, 0.01 * numbers)
        )
        out.update(hook_hits=hook_hits, focus="streamer")
    out["pre_score"] = round(score, 4)
    return out


def _chat_spikes(chat: dict, duration: float) -> list[tuple[float, float]]:
    """Windows around the biggest chat spikes — the moments CHAT saw, even when
    the streamer barely spoke (the play itself is the moment). Bins are already
    rebased onto the post-trim timeline. Returns (t0, t1) sorted by spike size."""
    bin_s, start = chat["bin"], chat["start"]
    msgs, hype = chat["msgs"], chat["hype"]
    if len(msgs) < 8:
        return []
    heat = [m + 4.0 * h for m, h in zip(msgs, hype)]      # emotes count 4× a plain msg
    p90 = sorted(heat)[max(0, int(0.9 * len(heat)) - 1)]
    thresh = max(p90, 5.0)
    runs: list[tuple[int, int, float]] = []
    i = 0
    while i < len(heat):
        if heat[i] >= thresh:
            j = i
            while j + 1 < len(heat) and heat[j + 1] >= 0.5 * thresh:
                j += 1
            runs.append((i, j, max(heat[i:j + 1])))
            i = j + 1
        else:
            i += 1
    runs.sort(key=lambda r: -r[2])
    out: list[tuple[float, float]] = []
    for i0, i1, _ in runs[:12]:
        t0 = max(0.0, start + i0 * bin_s - 5.0)           # a beat before the storm
        t1 = min(duration, start + (i1 + 1) * bin_s + 8.0)  # ...and the reaction after
        if t1 - t0 < 8.0:
            t1 = min(duration, t0 + 10.0)
        if t1 - t0 >= 8.0:
            out.append((round(t0, 2), round(t1, 2)))
    return out


def _snap(start: float, end: float, cuts: list[float], duration: float) -> tuple[float, float]:
    """Extend edges outward onto nearby scene cuts (never inward — never drop words)."""
    for c in cuts:
        if 0 <= start - c <= SNAP_S:
            start = c
        if 0 <= c - end <= SNAP_S:
            end = c
    return max(0.0, start), min(duration, end)


def _iou(a, b) -> float:
    inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    union = (a["end"] - a["start"]) + (b["end"] - b["start"]) - inter
    return inter / union if union > 0 else 0.0


def build_candidates(job: Job, cfg: Config, style: str = "talking",
                     chat: dict | None = None) -> list[dict]:
    transcript = load_json(job.transcript)
    energy = load_json(job.energy)
    cuts = load_json(job.cuts) if job.cuts.exists() else []
    duration = transcript["duration"]

    words = _flatten_words(transcript)
    if not words:
        raise RuntimeError("No words in transcript")
    splits = _split_indices(words)
    starts = [0] + [i + 1 for i in splits if 0 < i + 1 < len(words)]

    # "keep it whole" mode: the caller already decided what to keep — each window in
    # `cfg.spikes` is exactly the lead-in + hype + tail it asked for (live auto-clip
    # cuts 15 s before chat goes off and 10 s after it settles, see live.clip_window),
    # so that window IS the clip. No speech-boundary re-cutting, no shorter slice.
    if cfg.spikes and getattr(cfg, "whole_clip", False):
        whole: list[dict] = []
        for a, b in cfg.spikes:
            t0, t1 = max(0.0, float(a)), min(duration, float(b))
            if t1 - t0 < 3.0:
                continue
            seg = [w for w in words if t0 <= w["start"] <= t1]
            text = " ".join(w["word"] for w in seg)
            whole.append({
                "id": len(whole), "start": round(t0, 3), "end": round(t1, 3),
                "text": text,
                "word_start": seg[0]["gi"] if seg else 0,
                "word_end": seg[-1]["gi"] if seg else len(words) - 1,
                "spike_seed": True,
                **_pre_score(text, energy, t0, t1, style=style, chat=chat,
                             n_words=len(seg)),
            })
        if whole:
            whole.sort(key=lambda c: c["pre_score"], reverse=True)
            whole = whole[: cfg.max_candidates]
            whole.sort(key=lambda c: c["start"])
            for new_id, c in enumerate(whole):
                c["id"] = new_id
            save_json(job.candidates, whole)
            log.info("candidates: %d spike window(s) kept whole (%.0fs each)", len(whole),
                     sum(c["end"] - c["start"] for c in whole) / len(whole))
            job.emit("candidates", 0.30, f"{len(whole)} spike window(s) kept whole")
            return whole

    raw: list[dict] = []
    si = 0  # index into `starts`
    while si < len(starts):
        p = starts[si]
        t0 = words[p]["start"]
        # smallest end split reaching clip_min
        e_idx = None
        for cand in [s for s in splits if s >= p]:
            if words[cand]["end"] - t0 >= cfg.clip_min:
                e_idx = cand
                break
        if e_idx is None:  # tail of video: take the rest if long enough
            if words[-1]["end"] - t0 >= min(cfg.clip_min, 12.0) and len(raw) >= 0:
                e_idx = len(words) - 1
            else:
                break
        # don't exceed clip_max: back off to the last split within the cap
        capped = [s for s in splits if p <= s <= e_idx and words[s]["end"] - t0 <= cfg.clip_max]
        if capped and words[e_idx]["end"] - t0 > cfg.clip_max:
            e_idx = capped[-1]
        t1 = words[e_idx]["end"]
        if t1 - t0 < 8.0:
            break

        seg_words = words[p: e_idx + 1]
        text = " ".join(w["word"] for w in seg_words)
        s_start, s_end = _snap(t0, t1, cuts, duration)
        cand = {
            "id": len(raw),
            "start": round(s_start, 3),
            "end": round(s_end, 3),
            "text": text,
            "word_start": seg_words[0]["gi"],
            "word_end": seg_words[-1]["gi"],
            **_pre_score(text, energy, t0, t1, style=style, chat=chat,
                         n_words=len(seg_words)),
        }
        if not any(_iou(cand, kept) > 0.75 for kept in raw):
            raw.append(cand)

        # slide: next window starts ~25% before this one ended
        target = t1 - OVERLAP * (t1 - t0)
        nxt = next((idx for idx in range(si + 1, len(starts)) if words[starts[idx]]["start"] >= target), len(starts))
        if nxt <= si:
            nxt = si + 1
        si = nxt

    # live-mode spikes (Option B): when the live watcher handed us windows, clip
    # ONLY those — keep the speech windows that overlap a spike and seed a window
    # for any spike the speech pass missed (pure-gameplay hype with little talk).
    if cfg.spikes:
        sp = [(float(a), float(b)) for a, b in cfg.spikes]

        def _centred(c: dict) -> bool:
            """Does this window actually contain the hype? A speech window that
            merely brushes the end of a spike would make a clip that rambles for a
            minute and *then* hits the moment chat reacted to — reject those."""
            for t0, t1 in sp:
                mid = 0.5 * (t0 + t1)          # chat peaks mid-spike; the play lands just before
                if c["start"] <= mid <= c["end"]:
                    span = max(0.1, c["end"] - c["start"])
                    if (mid - c["start"]) <= 0.7 * span:     # not crammed into the last 30%
                        return True
            return False

        raw = [c for c in raw if _centred(c)]
        n_seed = 0
        for t0, t1 in sp:
            seg_words = [w for w in words if t0 <= w["start"] <= t1]
            if len(seg_words) < 2:
                continue
            s_start, s_end = _snap(t0, t1, cuts, duration)
            txt = " ".join(w["word"] for w in seg_words)
            cand = {"id": -1, "start": round(s_start, 3), "end": round(s_end, 3),
                    "text": txt, "word_start": seg_words[0]["gi"],
                    "word_end": seg_words[-1]["gi"], "spike_seed": True,
                    **_pre_score(txt, energy, t0, t1, style=style, chat=chat,
                                 n_words=len(seg_words))}
            if not any(_iou(cand, kept) > 0.6 for kept in raw):
                raw.append(cand)
                n_seed += 1
        log.info("live spikes: kept %d overlapping windows + seeded %d spike windows",
                 len(raw), n_seed)

    # chat-triggered seeds: windows centered on the biggest chat spikes, which
    # speech-boundary windows can miss entirely (pure gameplay moments, crowd
    # reactions to something the streamer says little about)
    if chat:
        n_seed = 0
        for t0, t1 in _chat_spikes(chat, duration):
            seg_words = [w for w in words if t0 <= w["start"] <= t1]
            if len(seg_words) < 3:
                continue
            s_start, s_end = _snap(t0, t1, cuts, duration)
            cand = {
                "id": -1,
                "start": round(s_start, 3),
                "end": round(s_end, 3),
                "text": " ".join(w["word"] for w in seg_words),
                "word_start": seg_words[0]["gi"],
                "word_end": seg_words[-1]["gi"],
                "chat_seed": True,
                **_pre_score(" ".join(w["word"] for w in seg_words), energy, t0, t1,
                             style=style, chat=chat, n_words=len(seg_words)),
            }
            if not any(_iou(cand, kept) > 0.6 for kept in raw):
                raw.append(cand)
                n_seed += 1
        if n_seed:
            log.info("chat trigger: seeded %d windows at chat spikes", n_seed)

    raw.sort(key=lambda c: c["pre_score"], reverse=True)
    kept = raw[: cfg.max_candidates]
    kept.sort(key=lambda c: c["start"])
    for new_id, c in enumerate(kept):
        c["id"] = new_id

    save_json(job.candidates, kept)
    log.info("candidates: %d windows kept (of %d proposed), %.0fs–%.0fs each",
             len(kept), len(raw),
             min((c["end"] - c["start"] for c in kept), default=0),
             max((c["end"] - c["start"] for c in kept), default=0))
    job.emit("candidates", 0.30, f"{len(kept)} candidate moments proposed")
    return kept
