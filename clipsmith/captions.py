"""Stage 9: Shorts-style ASS subtitles — 1-2 word bursts, single color.

Each caption event holds 1-2 words in plain white (no keyword color, no karaoke
sweep). The word currently being spoken sits ~15 % larger than its neighbour:
in a 2-word event the first word starts big and shrinks as the second pops up.
Optional contextual emojis via Segoe UI Emoji.
"""

from __future__ import annotations

import re

from . import hooktext

# ASS colors are &HBBGGRR& — everything rests in white now.
REST = "&H00FFFFFF&"
OUTLINE = "&H00000000&"

BASE_FS = 118          # resting word size (px at PlayRes 1080x1920)
ACTIVE_FS = 136        # size of the word being spoken (~15 % bigger)

EMOJI_MAP = {
    "money": "💰", "million": "💰", "billion": "💰", "cash": "💰",
    "crazy": "🤯", "insane": "🤯", "mind": "🤯", "wow": "😮",
    "love": "❤️", "amazing": "🔥", "best": "🔥", "never": "🚫",
    "secret": "🤫", "why": "🤔", "stop": "🛑", "time": "⏰",
    "people": "👀", "everyone": "👀", "nobody": "👀", "look": "👀",
    "big": "😱", "scared": "😱", "hate": "😡", "angry": "😡",
    "laugh": "😂", "funny": "😂", "idea": "💡", "success": "🚀",
}
_PUNCT = re.compile(r"[.!?…,:;]$")


def _ass_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _escape(text: str) -> str:
    return text.replace("{", "(").replace("}", ")").replace("\n", " ")


def _group_words(words: list[dict]) -> list[list[dict]]:
    """1-2 word caption events — break on the 2nd word, a pause, or punctuation."""
    groups: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        if cur and (len(cur) >= 2
                    or w["start"] - cur[-1]["end"] > 0.45
                    or _PUNCT.search(cur[-1]["word"])):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


# ---------------------------------------------------------------------------
# the hook banner
# ---------------------------------------------------------------------------
# Built against what the clipping platforms actually ship. Submagic's font
# census (Oct–Nov 2026) puts Montserrat at 34.8 % of exports and Anton at 6.0 %;
# the dominant "Hormozi" clip look is Montserrat Black/ExtraBold, white, ALL
# CAPS, thick black outline. Accent discipline matters as much as the font:
# "one base colour, one accent, black outline" — three or more brights read as
# chaos, and more than one accented word per line reads as noise. So the banner
# is white with exactly ONE word picked out, in a colour chosen by what the
# hook is about.
HOOK_FONT = "Montserrat Black"   # bundled OFL face — the market's default clip font
HOOK_TEXT = "&H00FFFFFF&"        # pure white: 21:1 against the black outline
HOOK_OUTLINE = "&H00000000&"
HOOK_MAX_CHARS = 68              # two lines of it at the smallest allowed size
HOOK_MAX_FS = 150                # px at PlayRes 1080x1920 — the hook is the
                                 # largest class on screen (captions are 10-15 %)
HOOK_MIN_FS = 48
HOOK_ADV = 0.66                  # avg advance per ALL-CAPS char, in em — measured
                                 # off Montserrat Black over representative hooks
                                 # (0.56–0.68 em/char); the old 0.56 under-sized
                                 # and let long banners overflow their margin
HOOK_TEXT_W = 1080 - 2 * 44      # usable width between the hook margins

# one accent, picked by the hook's valence. ASS packs colour as &H AABBGGRR & —
# alpha, then blue, then green, then red — so #F7C204 is written 0004C2F7, not
# 00F7C204 (which decodes as a cyan).
_ACCENT_YELLOW = "&H0000E6FF&"   # #FFE600 — electric keyword yellow, louder than
                                 # the old Hormozi #F7C204 and still ~10:1 on black
_ACCENT_GREEN = "&H0088FF00&"    # #00FF88 — neon mint, a win landed
_ACCENT_RED = "&H00552DFF&"      # #FF2D55 — neon rose, a loss, a death, urgency

_WIN_WORDS = frozenset("""
    won win wins clutch ace first best record broke broken wiped wipes swept
    kill kills caught found finally unreal impossible secret exposed leak leaks
""".split())
_LOSE_WORDS = frozenset("""
    lost lose loses died dies banned cursed cheat cheating hack hacked nerfed
    broken worst fail fails illegal accidentally
""".split())


def _accent_for(hook: str) -> str:
    """The single accent colour for this banner, chosen by what the hook claims."""
    toks = {re.sub(r"[^a-z]", "", w.lower()) for w in hook.split()}
    toks.discard("")
    if toks & _LOSE_WORDS:
        return _ACCENT_RED
    if toks & _WIN_WORDS:
        return _ACCENT_GREEN
    return _ACCENT_YELLOW        # numbers, questions, everything else


def _clean_hook(text: str, limit: int = HOOK_MAX_CHARS) -> str:
    """Banner text on one line: no braces/quotes, trimmed to `limit` chars."""
    t = re.sub(r"\s+", " ", str(text or "")).strip().strip('"“”\'')
    t = t.replace("{", "(").replace("}", ")")
    if len(t) > limit:                       # never cut mid-word
        t = t[:limit].rsplit(" ", 1)[0]
    return t.strip()


# strong words that carry a hook — colored before anything else
_PUNCH_WORDS = {"broke", "broken", "record", "world", "crazy", "insane", "clutch",
                "win", "wins", "won", "lost", "loses", "died", "dies", "first", "last",
                "best", "worst", "secret", "caught", "found", "finally", "cursed",
                "never", "nobody", "everyone", "only", "1", "hp", "kill", "kills",
                "hit", "wiped", "wipes", "swept", "leak", "leaks", "leaked", "exposed",
                "banned", "cheat", "cheating", "hack", "hacked", "nerfed", "broken",
                "alone", "unreal", "impossible", "illegal", "accidentally"}
# weaker filler emphasis — only colored if no punch word is present
_HYPE_WORDS = {"why", "how", "what", "who", "wait", "no", "not", "just", "did", "does",
               "is", "can", "could", "really", "even"}
# words that must never carry the color — they carry no part of the claim
_FILLER = {"the", "a", "an", "and", "but", "or", "to", "of", "in", "on", "at", "by",
           "with", "for", "from", "as", "it", "its", "he", "she", "they", "them",
           "his", "her", "their", "you", "your", "we", "our", "i", "me", "my", "be",
           "been", "being", "am", "are", "was", "were", "has", "have", "had", "do",
           "this", "that", "these", "those", "so", "if", "then", "than", "too",
           "very", "more", "most", "much", "many", "about", "into", "over", "out",
           "up", "down", "off", "again", "there", "here", "when", "where", "while",
           "because", "before", "after", "like", "get", "got", "go", "going", "come"}


def _hook_size(chars: int) -> tuple[int, int]:
    """(font size, line count). A single line only while that line stays
    genuinely big (≥96 px); otherwise wrap to three lines and grow — viral
    banners run big and wrapped, not thin and wide. Three lines at 2.6× the
    one-line size leaves ~15 % width slack so greedy word wrap still lands on
    three lines; two lines capped every mid-length hook at ~90 px."""
    if chars <= 0:
        return HOOK_MAX_FS, 1
    one = HOOK_TEXT_W / (HOOK_ADV * chars)
    if one >= 96:
        return int(max(HOOK_MIN_FS, min(HOOK_MAX_FS, one))), 1
    return int(max(HOOK_MIN_FS, min(HOOK_MAX_FS, round(2.6 * one)))), 3


def _hook_margin(fs: int, lines: int, split_mode: bool) -> int:
    """Where the banner sits, in px from the top of the frame.

    Centred on 16 % of frame height with a 210 px floor: high enough to read as
    a title hook over the action, but clear of TikTok's top dead zone — the
    username, sound label and For You/Following tabs own the top ~10 % (192 px),
    and the old 200 px sat inside it. Earlier centres (30 %, then 20 %) sank
    too far into the middle band. Split layout keeps the banner on the
    facecam/gameplay seam instead, where the seam sits at ~640 on a 1920-tall
    PlayRes."""
    if split_mode:
        return 575
    block = lines * fs * 1.25          # ~1.3x line height
    return int(max(210, min(780, round(0.16 * 1920 - block / 2))))


def _hook_groups(hook: str, words: list | None = None) -> list[list[int]]:
    """Token indices of the ≤2 things to pick out in colour (a named phrase can
    span tokens — "1 HP" is coloured as one run). The metadata pass names them;
    when it doesn't, fall back to number > punch word > hype word > longest real word."""
    toks = hook.split(" ")
    if len(toks) < 2:
        return []
    core = [re.sub(r"[^A-Z0-9]", "", t) for t in toks]
    used: set[int] = set()
    groups: list[list[int]] = []

    def add(idxs: list[int]) -> None:
        if idxs and not used.intersection(idxs):
            used.update(idxs)
            groups.append(idxs)

    for want in (words or [])[:2]:              # what the LLM said to point at
        phrase = re.sub(r"[^A-Z0-9]", "", str(want).upper())
        if len(phrase) < 2:
            continue
        hit = None
        for i in range(len(core)):              # the whole phrase, tokens glued
            joined = ""
            for j in range(i, min(i + 3, len(core))):
                joined += core[j]
                if joined == phrase and not used.intersection(range(i, j + 1)):
                    hit = list(range(i, j + 1))
                    break
            if hit:
                break
        if not hit:                             # else any word of it
            parts = sorted({re.sub(r"[^A-Z0-9]", "", p)
                            for p in str(want).upper().split()}, key=len, reverse=True)
            for p in parts:
                if len(p) < 2:
                    continue
                for i, c in enumerate(core):
                    if i not in used and c and (c == p
                                                or (len(p) >= 4 and (p in c or c in p))):
                        hit = [i]
                        break
                if hit:
                    break
        add(hit or [])

    def take(pred) -> None:
        if len(groups) >= 2:
            return
        for i, c in enumerate(core):
            if i not in used and c and pred(c):
                add([i])
                return

    take(lambda c: any(ch.isdigit() for ch in c))
    take(lambda c: c.lower() in _PUNCH_WORDS)
    take(lambda c: c.lower() in _HYPE_WORDS)
    take(lambda c: c.lower() in _PUNCH_WORDS)
    while len(groups) < 2:                      # last real word — usually the noun
        rest = [i for i, c in enumerate(core)
                if i not in used and len(c) >= 4 and c.lower() not in _FILLER]
        if not rest:
            break
        add([max(rest, key=lambda i: (len(core[i]), i))])
    return groups[:2]


def _hook_with_accent(hook: str, words: list | None = None) -> str:
    """Pick out the ONE word that carries the hook, and case the banner the way
    short banners are cased.

    Two rules from the platforms drive this. Caps punch at three or four words
    and stop working above that — long ALL-CAPS lines shout and swallow proper
    nouns ("GEMINI" reads as noise where "Gemini" reads as a name). And more
    than one accented word per line reads as noise, so the second keyword the
    model names is dropped rather than coloured."""
    accent = _accent_for(hook)
    groups = _hook_groups(hook.upper(), words)   # matching is case-insensitive
    target = set(groups[0]) if groups else set()
    toks = hook.split(" ")
    # Caps punch at three or four words; above that sentence case reads better
    # and keeps proper nouns legible. An all-caps input stays all caps rather
    # than coming out half-shouted ("Did ONE DECK JUST become THREE SACKS?").
    upper = len(toks) <= 4 or all(t.isupper() for t in toks if t.isalpha())
    out: list[str] = []
    for i, tok in enumerate(toks):
        cased = (tok.upper() if upper
                 else (tok[:1].upper() + tok[1:] if i == 0 else tok))
        if i in target:
            core = re.match(r"[^A-Za-z0-9]*([A-Za-z0-9]+)(.*)", cased)
            if core:                             # the colour reads as one run
                cased = f"{{\\c{accent}}}{core.group(1)}{{\\c}}" + core.group(2)
        out.append(cased)
    return " ".join(out)


def build_ass(words: list[dict], clip_start: float, highlight_words: list[str],
              emojis: bool = True, hook_text: str | None = None,
              clip_dur: float = 0.0, chat_lines: list | None = None,
              cta_text: str | None = None, split_mode: bool = False,
              hook_plate: bool = False, hook_words: list | None = None,
              hook_scale: float = 1.0, hook_mv_override: int = 0,
              hook_end: float | None = None, hook_glow: bool = True) -> str:
    """words: transcript words (absolute times); returns ASS file content.

    highlight_words is accepted for API compatibility but no longer colors
    anything — captions are single-color by design; the spoken word is instead
    rendered slightly larger via \\t scale animation.

    hook_text: optional viral-hook banner shown over the upper-middle of the
    clip — Montserrat Black, white letters with a thick black outline and a soft
    shadow, ONE keyword picked out in an accent colour chosen by what the hook
    claims, sized so it stays on one or two lines. The text goes through
    `hooktext.polish` first, so a truncated or disfluent banner is repaired
    rather than burned. `hook_plate` adds the optional translucent dark plate
    behind it and `hook_glow` the faint accent halo under it.

    chat_lines: optional [[abs_time, text], …] of real VOD-chat messages from
    the spike inside this clip — shown one after another in small dark chat
    bubbles ("chat going wild" overlay, the stream-clip convention)."""
    rel = [{**w, "start": max(0.0, w["start"] - clip_start),
            "end": max(0.02, w["end"] - clip_start)} for w in words]
    rel = [w for w in rel if w["word"].strip()]

    # grammar first, ASS safety second. A banner that cannot be repaired into a
    # clean question or bold claim is dropped rather than burned — a weak line in
    # 110 px caps reads as a typo, not as a hook.
    polished = hooktext.polish(hook_text)
    hook_raw = _clean_hook(polished) if hooktext.is_hooky(polished) else ""
    hook = _hook_with_accent(hook_raw, hook_words)
    accent = _accent_for(hook_raw)
    hook_fs, hook_lines = _hook_size(len(hook_raw))
    hook_fs = max(40, round(hook_fs * hook_scale))
    hook_ol = max(4, round(hook_fs * 0.115))   # ~11 % of cap height, as measured
    hook_sh = max(2, round(hook_fs * 0.05))

    plate_style = (f"Style: HookPlate,{HOOK_FONT},{hook_fs},{HOOK_TEXT},{HOOK_TEXT},"
                   f"&H00000000&,&HA8000000&,-1,0,0,0,100,100,-1,0,3,{hook_ol * 2},0,"
                   f"8,44,44,120,1\n") if hook and hook_plate else ""
    # a faint accent-coloured halo under the banner — the colour the loud clip
    # styles carry, kept low enough to read as a rim and not as a smear
    glow_style = (f"Style: HookGlow,{HOOK_FONT},{hook_fs},{accent},{accent},{accent},"
                  f"{accent},-1,0,0,0,100,100,0,0,1,0,0,8,44,44,120,1\n") if hook and hook_glow else ""

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,Rubik,{BASE_FS},{REST},{REST},{OUTLINE},&H80000000&,-1,0,0,0,100,100,1,0,1,8,4,2,60,60,430,1
Style: Hook,{HOOK_FONT},{hook_fs},{HOOK_TEXT},{HOOK_TEXT},{HOOK_OUTLINE},{HOOK_OUTLINE},-1,0,0,0,100,100,-1,0,1,{hook_ol},{hook_sh},8,44,44,120,1
{plate_style}{glow_style}Style: Chat,Arial,46,&H00FFFFFF&,&H00FFFFFF&,&H00000000&,&HA0000000&,0,0,0,0,100,100,0,0,4,8,0,7,36,36,250,1
Style: CTA,Rubik,80,&H00FFFFFF&,&H00FFFFFF&,&H00000000&,&H80000000&,-1,0,0,0,100,100,1,0,1,10,6,2,40,40,150,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events: list[str] = []
    if hook and clip_dur > 0:
        hook_mv = (hook_mv_override if hook_mv_override > 0
                   else _hook_margin(hook_fs, hook_lines, split_mode))
        # the banner can live only through the hook moment and then exit fast —
        # hook_end is the seconds within the clip when it starts leaving
        hook_off = hook_end if hook_end and 0.0 < hook_end < clip_dur else clip_dur
        # pop-in: 60 % -> overshoot 112 % -> settle 100 % across ~6 frames. The
        # motion is over before you read it, which is the point of a hook entry.
        anim = (r"{\fscx60\fscy60\t(0,110,\fscx112\fscy112)"
                r"\t(110,190,\fscx100\fscy100)\fad(40,180)}")
        if hook_plate:  # the plate rides the same bounce, one layer underneath
            events.append(f"Dialogue: 0,0:00:00.00,{_ass_time(hook_off)},HookPlate,"
                          f",0,0,{hook_mv},,{anim}{hook}")
        if hook_glow:   # the halo sits under the sharp banner, same geometry —
                        # a loud neon rim, not a whisper: the colour splash that
                        # makes the white letters pop off a light background
            events.append(f"Dialogue: 1,0:00:00.00,{_ass_time(hook_off)},HookGlow,"
                          f",0,0,{hook_mv},,{anim}" + r"{\blur9\alpha&H60&}" + hook)
        events.append(f"Dialogue: 2,0:00:00.00,{_ass_time(hook_off)},Hook,,0,0,{hook_mv},,"
                      + anim + hook)

    cta = _clean_hook(cta_text) if cta_text else ""
    if cta and clip_dur > 4.0:
        # outro call-to-action card: rises in the last 2.6 s with the same bounce
        cstart = max(0.0, clip_dur - 2.6)
        events.append(f"Dialogue: 4,{_ass_time(cstart)},{_ass_time(clip_dur)},CTA,,0,0,0,,"
                      r"{\fscx40\fscy40\t(0,140,\fscx108\fscy108)"
                      r"\t(140,220,\fscx100\fscy100)\fad(120,0)\an2}" + cta)

    if chat_lines:  # real chat messages, one bubble at a time, top-left
        lines = [(max(0.0, float(t) - clip_start), _escape(str(txt)).strip())
                 for t, txt in chat_lines]
        lines = [ln for ln in lines if ln[1] and (clip_dur <= 0 or ln[0] < clip_dur)]
        prev_end = 0.0
        for li, (t, txt) in enumerate(lines):
            t = max(t, prev_end)  # same-bin messages chain instead of stacking
            nxt = lines[li + 1][0] if li + 1 < len(lines) else t + 2.6
            end = min(max(t + 1.0, nxt), t + 2.6)
            if clip_dur > 0:
                end = min(end, clip_dur)
            if end > t:
                events.append(f"Dialogue: 3,{_ass_time(t)},{_ass_time(end)},Chat,,0,0,0,,"
                              f"{{\\fad(120,180)}}{txt}")
            prev_end = end

    a, b = str(BASE_FS), str(ACTIVE_FS)
    groups = _group_words(rel)
    for gi, group in enumerate(groups):
        ev_start = group[0]["start"]
        parts: list[str] = []
        for wi, w in enumerate(group):
            clean = _escape(w["word"])
            if len(group) == 1:
                ov = f"\\fscx{b}\\fscy{b}"                       # the only word = spoken word
            elif wi == 0:
                r1 = int(max(0.0, group[1]["start"] - ev_start) * 1000)
                ov = (f"\\fscx{b}\\fscy{b}"
                      f"\\t({max(0, r1 - 60)},{r1 + 60},\\fscx{a}\\fscy{a})")
            else:
                r1 = int(max(0.0, w["start"] - ev_start) * 1000)
                ov = (f"\\fscx{a}\\fscy{a}"
                      f"\\t({max(0, r1 - 60)},{r1 + 60},\\fscx{b}\\fscy{b})")
            parts.append("{" + ov + "}" + clean)
        text = " ".join(parts)
        if emojis and gi % 6 == 5:
            low_text = " ".join(w["word"].lower() for w in group)
            for kw, emo in EMOJI_MAP.items():
                if kw in low_text:
                    text += r" {\fn Segoe UI Emoji}" + emo
                    break
        start, end = group[0]["start"], group[-1]["end"] + 0.08
        if gi + 1 < len(groups):  # bursts must never overlap — clamp before the next word
            end = max(start + 0.05, min(end, groups[gi + 1][0]["start"]))
        events.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,{text}")

    return header + "\n".join(events) + "\n"
