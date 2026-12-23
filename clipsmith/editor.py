"""Global "editor's room" pass: after scoring, the LLM looks at the top candidates
together — each split into timestamped sentences — and re-cuts them the way a human
editor would: start on the hook line, end on the payoff, drop the redundant ones.

Candidate windows come from mechanical boundary detection; this pass fixes the two
things cheap heuristics can't: WHERE a clip should really start (the grabber line,
not the warm-up) and WHICH of the near-duplicates deserve the slot.

Returns the refined candidate list, or None on any problem — the pipeline then
falls back to plain score-order selection, so a flaky local model never breaks a job.
"""

from __future__ import annotations

import re

from .config import Config
from .llm import LLM
from .util import Job, log

_SENT_END = re.compile(r"[.!?…][\"'”’)\]]*$")
_PAUSE = 0.35

SYSTEM = """\
You are the head editor of a short-form clipping team. A first pass found candidate \
moments in a long video and scored them. You now see the best candidates split into \
timestamped sentences (S0, S1, ...). Your job:

1. CHOOSE the clips that will actually perform — at most {max_clips}. Drop weak ones \
and near-duplicates of a better candidate (keep only the better one).
2. For each chosen clip, set exact boundaries by sentence number:
   - start_sentence: the FIRST line a cold viewer needs. Cut every warm-up, greeting \
   or "so basically" lead-in. The clip must open on the hook.
   - end_sentence: the line that lands the payoff (punchline, kill, conclusion). Cut \
   trailing drift, but never cut before the payoff.
   - Boundaries must stay inside that candidate's own sentence range.
3. Prefer fewer strong clips over many mediocre ones.

{style_note}

Return ONLY JSON:
{{"clips":[{{"id":<candidate id>,"start_sentence":<int>,"end_sentence":<int>}}]}}
No prose, no other keys.\
"""

STYLE_NOTE_TALKING = ("This is talking content: a clip must be self-contained — a claim, "
                      "story or insight that lands with zero outside context.")
STYLE_NOTE_GAMING = ("This is a gaming stream: start the clip MID-TENSION — the first "
                     "second must already be action or a shout, never setup. The REACTION "
                     "is the payoff: end ABRUPTLY on the scream, laugh or punchline — not "
                     "on the kill feed or a cooldown chat — no trailing drift; the clip "
                     "should feel loopable. Aim for 15-30 s cuts (go shorter when the "
                     "moment is one single reaction; longer only when it truly needs it). "
                     "High chat hype in the signals means chat saw something — trust it. "
                     "Each candidate is tagged "
                     "[focus: gameplay] (the PLAY is the hook — chat spike, clutch, fight) "
                     "or [focus: streamer] (the PERSON is the hook — reaction, bit, rage). "
                     "Deliver a MIX of both: don't fill every slot with streamer/talking "
                     "moments when strong gameplay-action candidates exist, and vice versa.")


def _sentences(words: list[dict]) -> list[dict]:
    """Group a candidate's words into sentences by punctuation + pause gaps."""
    sents: list[dict] = []
    cur: list[dict] = []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end = bool(_SENT_END.search(w["word"])) or (nxt is not None and nxt["start"] - w["end"] >= _PAUSE)
        if end or nxt is None:
            sents.append({"start": cur[0]["start"], "end": cur[-1]["end"],
                          "text": " ".join(x["word"] for x in cur)})
            cur = []
    return sents


def _prompt(batch: list[tuple[dict, list[dict]]], scores: dict) -> str:
    parts = []
    for c, sents in batch:
        s = scores["scores"].get(str(c["id"]), {})
        head = (f"--- Candidate {c['id']} | score {s.get('total', '?')}/99 | "
                f"{c['end'] - c['start']:.0f}s")
        if c.get("focus"):
            head += f" | focus: {c['focus']}"
        head += " ---"
        sig = []
        if c.get("energy_zpeak"):
            sig.append(f"loudness spike +{c['energy_zpeak']:.1f}σ")
        if c.get("words_per_s"):
            sig.append(f"{c['words_per_s']:.1f} words/s")
        if c.get("chat_hype"):
            sig.append(f"chat hype {c['chat_hype']:.2f}")
        if sig:
            head += "\n[signal: " + ", ".join(sig) + "]"
        if s.get("reason"):
            head += f"\nfirst-pass take: {s['reason']}"
        lines = [f"S{i} [{sn['start']:.1f}-{sn['end']:.1f}]: {sn['text']}"
                 for i, sn in enumerate(sents)]
        parts.append(head + "\n" + "\n".join(lines))
    return "\n\n".join(parts) + "\n\nPick and cut the clips. Return the JSON object."


def editor_pass(job: Job, cfg: Config, llm: LLM, candidates: list[dict], scores: dict,
                all_words: list[dict], style: str = "talking",
                cuts: list[float] | None = None) -> list[dict] | None:
    """Re-cut the top candidates with one global LLM call. None => caller falls back."""
    by_id = {c["id"]: c for c in candidates}
    ranked = [by_id[i] for i in scores["ranked_ids"] if i in by_id]
    top = ranked[: cfg.editor_candidates]
    batch: list[tuple[dict, list[dict]]] = []
    for c in top:
        ws = [w for w in all_words if c["start"] - 0.05 <= w["start"] <= c["end"] + 0.05]
        sents = _sentences(ws)
        if sents:
            batch.append((c, sents))
    if not batch:
        return None

    job.emit("editor", 0.60, f"editor pass: re-cutting top {len(batch)} moments")
    system = SYSTEM.format(
        max_clips=cfg.max_clips,
        style_note=STYLE_NOTE_GAMING if style == "gaming" else STYLE_NOTE_TALKING)
    try:
        data = llm.chat_json(system, _prompt(batch, scores), temperature=0.2,
                             max_tokens=1500)
        rows = data.get("clips") if isinstance(data, dict) else data
        if isinstance(data, dict) and rows is None and "id" in data:
            rows = [data]
        if not isinstance(rows, list) or not rows:
            log.warning("editor pass: no usable clips in response — keeping first-pass cuts")
            return None
    except Exception as exc:
        log.warning("editor pass skipped (%s) — keeping first-pass cuts", str(exc)[:160])
        return None

    min_len = min(cfg.clip_min * 0.6, 12.0)
    refined: list[dict] = []
    seen_ids: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            cid = int(row.get("id"))
            s0 = int(row.get("start_sentence", 0))
            e0 = int(row.get("end_sentence", 0))
        except (TypeError, ValueError):
            continue
        pair = next(((c, s) for c, s in batch if c["id"] == cid), None)
        if pair is None or cid in seen_ids:
            continue
        c, sents = pair
        seen_ids.add(cid)
        c = dict(c)  # don't mutate the caller's list
        s0 = max(0, min(s0, len(sents) - 1))
        e0 = max(s0, min(e0, len(sents) - 1))
        new_start = max(0.0, sents[s0]["start"] - 0.15)
        new_end = sents[e0]["end"] + 0.25
        if cuts:
            for cut in cuts:
                if 0 <= new_start - cut <= 1.0:
                    new_start = cut
                if 0 <= cut - new_end <= 1.0:
                    new_end = cut
        if new_end - new_start >= min_len and new_end - new_start <= cfg.clip_max + 10:
            ws = [w for w in all_words if new_start - 0.05 <= w["start"] <= new_end + 0.05]
            c.update(start=round(new_start, 3), end=round(new_end, 3),
                     text=" ".join(w["word"] for w in ws) or c["text"], refined=True)
        refined.append(c)

    if not refined:
        return None
    n_cut = sum(1 for c in refined if c.get("refined"))
    log.info("editor pass: kept %d/%d candidates, re-cut %d", len(refined), len(batch), n_cut)
    job.emit("editor", 0.60, f"editor pass: kept {len(refined)} clips, tightened {n_cut}")
    return refined
