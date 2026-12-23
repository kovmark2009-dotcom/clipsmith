"""Stage 7: generate title / description / hashtags for the selected clips."""

from __future__ import annotations

import re

from . import hooktext
from .config import Config
from .llm import LLM
from .util import Job, log

_PROFANE = re.compile(r"\b(nigga|nigger|fuck\w*|shit|bitch\w*|asshole|dick|cunt|pussy)\b", re.I)

HOOK_SYSTEM = """\
You write ONE viral banner hook for a short gaming clip. Reply with ONLY JSON:
{"hook":"...","highlight":["word","word"]}
Rules: 5-10 words, max 68 chars, no trailing period, no quotes. It must be a QUESTION
the viewer has to see answered, or a BOLD CLAIM the clip pays off — a full thought
phrased the way someone would say it to a friend, never a label and never copied
verbatim from the transcript. No profanity, no filler ("you won't believe", "wait
for it"). Fold in a real number from the transcript if there is one.
"highlight" = the ONE word of the hook that carries it, spelled exactly as it appears
in the hook — that word is burned in colour. One accented word per line; two reads as noise.\
"""


def _weak(hook: str, text: str) -> bool:
    """A hook we refuse to burn: unrepairable, profane, or a transcript echo.

    The grammar pass is the gate. A banner that `hooktext.polish` cannot turn
    into a clean question or bold claim is not worth putting in 110 px caps —
    which is exactly how "…summarizing what you" and "crazy thing happened"
    used to reach the video."""
    h = str(hook or "").strip()
    if not h or _PROFANE.search(h):
        return True
    # same gate the renderer applies, so metadata never stores a hook that the
    # burn-in would then silently drop
    if not hooktext.is_hooky(h):
        return True
    p = hooktext.polish(h)
    norm = lambda s: re.sub(r"[^a-z0-9 ]", " ", s.lower())
    return norm(p) in norm(text)


def _burnable(hook: str, text: str) -> str:
    """The polished hook when it clears the gate, else "" — callers store this."""
    h = str(hook or "").strip()
    if _weak(h, text) or _PROFANE.search(h):
        return ""
    return hooktext.polish(h)


def _hook_words(row: dict) -> list[str]:
    """The two words to burn in colour — the model names them in "highlight"."""
    raw = row.get("highlight") or row.get("words") or []
    if isinstance(raw, str):
        raw = re.split(r"[,;]+", raw)
    return [str(w).strip().strip('"') for w in raw if str(w).strip()][:2]


def _clean_fallback(text: str) -> str:
    """Deterministic banner when the LLM gave us nothing.

    Composed from the transcript's punchiest complete clause and reframed as a
    question, so it is grammatical by construction. The old version echoed a
    transcript sentence verbatim, which is how truncated and disfluent banners
    ("…summarizing what you", "crazy thing happened") reached the video."""
    return hooktext.compose_hook(text)

SYSTEM = """\
You write TikTok/YouTube-Shorts metadata for short video clips. For each clip you get \
its transcript. Write metadata that would earn clicks WITHOUT lying — no claims the \
transcript doesn't support.

- title: max 80 chars, punchy, uses the clip's own words where possible, no clickbait the clip can't pay off, no quotes around it
- hook: the banner burned across the top of the clip — the on-screen text of real viral stream clips. 5-10 words, max 68 chars, present tense, no trailing period, no enclosing quotes. Two lines on screen is normal, so write a full thought, not a label. It must FRAME the moment, NOT repeat the first spoken line, and never name the payoff.
  ALWAYS write it as ONE of the two patterns that actually stop a scroll — a QUESTION or a BOLD CLAIM — never a bland description:
  * QUESTION (open a loop the viewer MUST see closed): "wait, did he just wipe the whole lobby??" / "how is this even legal in ranked?!" / "who let him cook for 40 minutes??" / "is this the new world record?!"
  * BOLD CLAIM (something outrageous the clip pays off, or hard stakes): "he just broke the entire game mode" / "1 HP, no armor, five enemies in the open" / "this has to be the most cursed clip online" / "nobody saw this coming, including him"
  Say it the way someone would tell a friend about it — casual, certain, a bit shocked.
  If the transcript contains real numbers (1v5, 39 kills, $50k, world record), fold them in — numbers make a claim credible.
  Build it around ONE power word: the number, or the verb, or the absurd noun ("broke", "1 HP", "cursed"). That word is burned in colour, so it has to carry the whole hook — never pick a filler word.
  Put exactly that one word (spelled exactly as it appears in the hook) in "highlight".
  NEVER: generic filler ("you won't believe", "wait for it", "watch till the end", "this is crazy"), the streamer's name, a hashtag, or anything the clip can't pay off.
- description: 1-2 sentences, plain
- hashtags: 8-12 lowercase tags, no '#': 5-8 niche tags naming exactly what happens in
  the clip, plus 2-4 broad tags that carry reach — a viral-tier post averages ~10 tags
  and a niche-only list under-reaches

Return ONLY JSON:
{"results":[{"id":<int>,"title":"...","hook":"...","highlight":["word","word"],"description":"...","hashtags":["tag1","tag2"]}]}
Include every id exactly once. Reply with the JSON object and nothing else.\
"""

_HOOK_TYPES = ("showcase", "expert", "contrarian", "number", "imperative", "story")


def _alts(row: dict, text: str) -> list[dict]:
    """The alternate openings to offer next to the chosen hook — validated with the
    same weak-hook gate, so a nonsense alt never reaches the re-cut button."""
    out: list[dict] = []
    for a in row.get("hook_alts") or []:
        if isinstance(a, str):
            a = {"hook": a, "highlight": []}
        if not isinstance(a, dict):
            continue
        h = str(a.get("hook") or "").strip().strip('"')
        if _weak(h, text) or any(h.lower() == o["hook"].lower() for o in out):
            continue
        out.append({"hook": h[:70], "highlight": _hook_words(a)})
        if len(out) == 2:
            break
    return out


def generate_metadata(llm: LLM, clips: list[dict]) -> dict[int, dict]:
    """clips: [{id, text}] -> {id: {title, description, hashtags}}"""
    if not clips:
        return {}
    prompt = "\n\n".join(
        f"--- Clip {c['id']} ---\n{c['text']}" for c in clips
    ) + "\n\nWrite metadata for every clip. Return the JSON object."
    # generous on purpose: a thinking model spends real budget reasoning before the
    # JSON, and a tight cap truncates it mid-thought — which reads as "bad JSON"
    data = llm.chat_json(SYSTEM, prompt, temperature=0.5,
                         max_tokens=min(8192, 2500 + 800 * len(clips)))
    if isinstance(data, dict):
        rows = data.get("results")
        if rows is None and "title" in data:
            rows = [data]  # single-clip runs sometimes skip the {"results": [...]} wrapper
    else:
        rows = data
    out: dict[int, dict] = {}
    if isinstance(rows, list):
        for n, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            try:
                cid = int(row["id"]) if "id" in row else (clips[n]["id"] if len(rows) == len(clips) else -1)
            except (TypeError, ValueError):
                continue
            tags = row.get("hashtags") or []
            if isinstance(tags, str):
                tags = tags.replace("#", " ").split()
            ht = str(row.get("hook_type") or "").strip().lower()
            out[cid] = {
                "title": str(row.get("title") or "").strip().strip('"')[:90],
                "hook": str(row.get("hook") or "").strip().strip('"')[:70],
                "hook_words": _hook_words(row),
                "hook_type": ht if ht in _HOOK_TYPES else "",
                "hook_alts": _alts(row, clips[n]["text"] if n < len(clips) else ""),
                "description": str(row.get("description") or "").strip()[:280],
                "hashtags": [str(t).strip().lstrip("#").lower().replace(" ", "-")
                             for t in tags if str(t).strip()][:12],
            }
    missing = [c for c in clips if c["id"] not in out]
    if missing:
        # local models sometimes answer with reasoning prose instead of JSON —
        # one cold retry for just the missing clips
        log.info("metadata: retrying %d clip(s) at low temperature", len(missing))
        try:
            prompt2 = "\n\n".join(f"--- Clip {c['id']} ---\n{c['text']}" for c in missing) + \
                "\n\nReturn ONLY the JSON object now. No analysis, no explanation."
            data2 = llm.chat_json(SYSTEM, prompt2, temperature=0.1,
                                  max_tokens=min(4096, 1500 + 600 * len(missing)))
            rows2 = data2.get("results") if isinstance(data2, dict) else data2
            if isinstance(rows2, list):
                for n, row in enumerate(rows2):
                    if not isinstance(row, dict):
                        continue
                    try:
                        cid = int(row["id"]) if "id" in row else missing[n]["id"]
                    except (TypeError, ValueError):
                        continue
                    if cid in out or cid not in {c["id"] for c in missing}:
                        continue
                    ht = str(row.get("hook_type") or "").strip().lower()
                    out[cid] = {
                        "title": str(row.get("title") or "").strip().strip('"')[:90],
                        "hook": str(row.get("hook") or "").strip().strip('"')[:70],
                        "hook_words": _hook_words(row),
                        "hook_type": ht if ht in _HOOK_TYPES else "",
                        "hook_alts": _alts(row, missing[n]["text"] if n < len(missing) else ""),
                        "description": str(row.get("description") or "").strip()[:280],
                        "hashtags": [str(t).strip().lstrip("#").lower().replace(" ", "-")
                                     for t in (row.get("hashtags") or []) if str(t).strip()][:12],
                    }
        except Exception as exc:
            log.warning("metadata retry failed: %s", str(exc)[:160])
    for c in clips:  # never ship a weak/empty banner
        m = out.setdefault(c["id"], {})
        if _weak(m.get("hook", ""), c["text"]):
            # batch prompts go stale on short chatter — ask once, per clip, cold
            try:
                r = llm.chat_json(HOOK_SYSTEM, f"Transcript:\n{c['text'][:900]}",
                                  temperature=0.4, max_tokens=160)
                r = r if isinstance(r, dict) else {}
                cand = str(r.get("hook", "")).strip().strip('"')
                if not _weak(cand, c["text"]):
                    m["hook"] = cand
                    m["hook_words"] = _hook_words(r)
            except Exception:
                pass
        if _weak(m.get("hook", ""), c["text"]):
            m["hook"] = _clean_fallback(c["text"])
            m["hook_words"] = []      # no words named — the heuristic picks them
        m.setdefault("hook_words", [])
        if not m.get("title"):
            m["title"] = (c["text"].strip().split(". ")[0][:70] or f"Clip {c['id'] + 1}")
    ask_hook_patterns(llm, clips, out)
    log.info("metadata generated for %d/%d clips", len(out), len(clips))
    return out


HOOKPAT_SYSTEM = """\
You classify viral clip openings and write alternates. Reply with ONLY JSON:
{"results":[{"id":<int>,"hook_type":"...","hook_alts":["alt one","alt two"]}]}
hook_type is one of: showcase (leads with the outcome, result or number on screen),
expert (credibility + curiosity gap), contrarian (rejects a common belief), number
(an odd, precise figure), imperative (a direct command), story (a "let me tell you
about…" setup — the weakest opening measured across 34k viral clips).
hook_alts: two alternate banner hooks for the same clip — 5-10 words each, max 68
chars, a question or a bold claim the clip pays off, no profanity, no filler. When
the clip's own hook is a story open or flat, the alts must use stronger patterns.\
"""


def ask_hook_patterns(llm: LLM, clips: list[dict], metas: dict[int, dict]) -> None:
    """Fill hook_type / hook_alts in a separate small call. The batch metadata
    prompt is long, and a 27B-class model starts rambling when the alternates ride
    along in it; a focused call answers clean JSON — and when the batch call failed
    entirely, the alts it returns are still worth offering over a fallback hook."""
    if not metas:
        return
    by_id = {c["id"]: c["text"] for c in clips}
    prompt = "\n\n".join(
        f"--- Clip {cid} ---\nhook: {m.get('hook', '')}\ntranscript: {by_id.get(cid, '')[:600]}"
        for cid, m in sorted(metas.items())) + "\n\nClassify every clip. Return the JSON object."
    try:
        data = llm.chat_json(HOOKPAT_SYSTEM, prompt, temperature=0.3,
                             max_tokens=min(3000, 600 + 250 * len(metas)))
    except Exception as exc:
        log.info("hook patterns unavailable (%s)", str(exc)[:120])
        return
    rows = data.get("results") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            cid = int(row["id"])
        except (TypeError, ValueError, KeyError):
            continue
        m = metas.get(cid)
        if m is None:
            continue
        ht = str(row.get("hook_type") or "").strip().lower()
        m["hook_type"] = ht if ht in _HOOK_TYPES else ""
        m["hook_alts"] = _alts({"hook_alts": row.get("hook_alts")}, by_id.get(cid, ""))
