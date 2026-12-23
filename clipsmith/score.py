"""Stage 6: rank candidate moments with the local LLM using an OpusClip-style rubric.

Each candidate gets hook / flow / value / trend (0-25 each) -> total 0-99, a
one-line reason, and the words worth highlighting in captions.
"""

from __future__ import annotations

from .config import Config
from .llm import LLM
from .util import Job, load_json, log, save_json

SYSTEM_TALKING = """\
You are a short-form video editor who finds the most viral-worthy moments in long videos \
(podcasts, interviews, streams, talks) for TikTok, Reels and YouTube Shorts.

You will receive numbered candidate segments, each with its transcript text and duration.
Score EACH candidate 0-25 on every dimension:
- hook: does the FIRST sentence stop the scroll? (a bold claim, question, or surprising statement scores high; "so yeah, um" scores low). Lead with the outcome, a number, or a contrarian claim: measured over 34k viral clips, story-setup openers ("let me tell you about…") are the weakest hook type and score low here
- flow: does it build or progress so a viewer keeps watching to the end?
- value: emotional resonance, payoff, humor, insight, or quotability for a general audience
- trend: evergreen shareability / niche appeal (you have no live trend data — judge timeless appeal)

Rules:
- A clip must make sense with zero outside context. If it references "that thing" or needs prior context, cap flow at 10.
- Prefer segments that start mid-energy with a strong claim over long warm-ups.
- The [signal: …] line is measured audio/chat data — treat a loudness spike or high chat hype as evidence the moment actually got exciting.
- highlight_words: pick 3-8 exact words from that segment's text (as they appear, lowercase ok) \
that deserve color emphasis in captions — numbers, punchwords, emotional peaks.
- total = hook + flow + value + trend, capped at 99.

Return ONLY JSON of this exact shape:
{"results":[{"id":<int>,"hook":<int>,"flow":<int>,"value":<int>,"trend":<int>,"total":<int>,"reason":"<one short sentence>","highlight_words":["..."]}]}
Include every candidate id exactly once. No other keys, no prose.\
"""

SYSTEM_GAMING = """\
You are a gaming-clip editor who finds the moments from a stream/VOD that actually \
get clipped and shared on TikTok, Reels and YouTube Shorts (clutches, rage, fails, \
unbelievable plays, genuine laughter, chat going wild).

You will receive numbered candidate segments, each with transcript text, duration and \
measured signals. Score EACH candidate 0-25 on every dimension:
- hook: do the FIRST seconds grab? immediate action, a shout, or an "what the—" moment; setup/warm-up scores low. An opening that shows the outcome or a hard number beats a warm-up; story setups score low
- flow: does the action or bit escalate to a payoff inside the clip (kill, win, fail, punchline)?
- value: hype / comedy / clipability for a gaming audience — would a viewer send this to a friend?
- trend: evergreen appeal for the niche (no live trend data — judge timeless appeal)

Rules:
- A clip must land with zero outside context; a random fight that reads as noise caps value at 10.
- [signal: …] lines are measured: loudness spike (σ vs the stream's own baseline), speech rate, and chat hype (0-1, message velocity + Pog/emote density). High chat hype is the strongest evidence something happened — weight it heavily.
- Commentary alone ("okay he's rotating…") is not a clip; the moment needs a peak.
- The REACTION is the payoff: a moment with both the event and a big streamer reaction (scream, laugh, shout — loudness spike, exclamation marks) outranks a pure-skill play. A pure-skill play only travels with visible stakes in the text (1v5, clutch numbers, record, prize).
- A candidate marked "chat-spike window" was chosen because chat went wild there — judge it on the action/reaction, not word count: a 3-second scream after a clutch can be a top clip.
- highlight_words: pick 3-8 exact words from that segment's text (as they appear, lowercase ok) \
that deserve color emphasis in captions — shout words, numbers, punchlines.
- total = hook + flow + value + trend, capped at 99.

Return ONLY JSON of this exact shape:
{"results":[{"id":<int>,"hook":<int>,"flow":<int>,"value":<int>,"trend":<int>,"total":<int>,"reason":"<one short sentence>","highlight_words":["..."]}]}
Include every candidate id exactly once. No other keys, no prose.\
"""

SYSTEM = SYSTEM_TALKING  # back-compat import


def _clamp(v, lo: int, hi: int, default: int = 0) -> int:
    try:
        return max(lo, min(hi, int(round(float(v)))))
    except (TypeError, ValueError):
        return default


def _normalize(entry: dict) -> dict:
    hook = _clamp(entry.get("hook"), 0, 25)
    flow = _clamp(entry.get("flow"), 0, 25)
    value = _clamp(entry.get("value"), 0, 25)
    trend = _clamp(entry.get("trend"), 0, 25)
    total = _clamp(entry.get("total"), 0, 99, default=hook + flow + value + trend)
    total = min(99, total if total else hook + flow + value + trend)
    hw = entry.get("highlight_words") or []
    if isinstance(hw, str):
        hw = [hw]
    return {
        "hook": hook, "flow": flow, "value": value, "trend": trend, "total": total,
        "reason": str(entry.get("reason") or "").strip()[:200],
        "highlight_words": [str(w).strip().lower() for w in hw if str(w).strip()][:12],
    }


def _signal_line(c: dict) -> str:
    bits = [f"loudness {c.get('energy_mean', 0):.2f}"]
    z = c.get("energy_zpeak", 0)
    if z:
        bits.append(f"spike +{z:.1f}σ")
    if c.get("words_per_s"):
        bits.append(f"{c['words_per_s']:.1f} words/s")
    if c.get("chat_hype"):
        bits.append(f"chat hype {c['chat_hype']:.2f}")
    if c.get("chat_seed"):
        bits.append("chat-spike window — chat exploded here, speech may be sparse")
    return f"[signal: {', '.join(bits)}]"


def _batch_prompt(batch: list[dict]) -> str:
    parts = []
    for c in batch:
        dur = c["end"] - c["start"]
        parts.append(f"--- Candidate {c['id']} ({dur:.0f}s) ---\n{_signal_line(c)}\n{c['text']}")
    return "\n\n".join(parts) + "\n\nScore all candidates above. Return the JSON object."


def score_candidates(job: Job, cfg: Config, llm: LLM | None = None,
                     style: str = "talking") -> dict:
    candidates = load_json(job.candidates)
    llm = llm or LLM(cfg)
    llm.check()
    system = SYSTEM_GAMING if style == "gaming" else SYSTEM_TALKING
    job.emit("score", 0.32, f"ranking {len(candidates)} candidates with {cfg.model}")

    results: dict[int, dict] = {}
    per = max(3, cfg.candidates_per_call)
    batches = [candidates[i:i + per] for i in range(0, len(candidates), per)]

    for bi, batch in enumerate(batches):
        log.info("scoring batch %d/%d (%d candidates)…", bi + 1, len(batches), len(batch))
        data = llm.chat_json(system, _batch_prompt(batch), temperature=0.2,
                             max_tokens=min(8192, 2000 + 600 * len(batch)))
        if isinstance(data, dict):
            rows = data.get("results")
            if rows is None and ("total" in data or "hook" in data):
                rows = [data]  # single-candidate runs sometimes skip the {"results": [...]} wrapper
        else:
            rows = data
        if not isinstance(rows, list):
            raise ValueError(f"Unexpected scoring response shape: {str(data)[:300]}")
        for row in rows:
            if isinstance(row, dict) and "id" in row:
                try:
                    cid = int(row["id"])
                except (TypeError, ValueError):
                    continue
                results[cid] = _normalize(row)
        job.emit("score", 0.32 + 0.28 * (bi + 1) / len(batches),
                 f"scored {min((bi + 1) * per, len(candidates))}/{len(candidates)} candidates")

    for c in candidates:  # model skipped some ids? give them a floor score
        results.setdefault(c["id"], {"hook": 0, "flow": 0, "value": 0, "trend": 0,
                                     "total": 1, "reason": "model omitted this candidate",
                                     "highlight_words": []})

    ranked = sorted(candidates, key=lambda c: results[c["id"]]["total"], reverse=True)
    out = {
        "model": cfg.model,
        "scores": {str(cid): results[cid] for cid in results},
        "ranked_ids": [c["id"] for c in ranked],
    }
    save_json(job.scores, out)
    top = [f"{results[c['id']]['total']}@{c['start']:.0f}s" for c in ranked[:5]]
    log.info("top candidates: %s", ", ".join(top))
    return out
