"""Grammar + style repair for on-screen hook banners.

A hook is burned into the video in heavy caps at ~100 px, so every defect is
loud: a clause cut off mid-thought, a doubled "if they, if they", a missing
article, a question mark stapled onto a statement. The transcript is spoken
language — full of disfluency — and both the metadata model and the
deterministic fallback lift text straight out of it, so defects arrive
ready-made. The old fallback made this worst of all: it echoed a transcript
sentence verbatim, which is why banners like "rafaelsharon locked in on Tore Up
and crazy thing happened" and "…summarizing what you" shipped.

This module is the single choke point every hook passes through — the model's
hook, the fallback, a manual override and a re-cut alike. It repairs whatever
can be repaired deterministically and reports what cannot, so the caller can
regenerate instead of burning something sloppy.
"""

from __future__ import annotations

import re

__all__ = ["polish", "problems", "is_hooky", "to_question", "compose_hook", "sanitize"]

MAX_CHARS = 68
MIN_WORDS = 3

# ---------------------------------------------------------------------------
# filler that never belongs in a burned-in banner
# ---------------------------------------------------------------------------
# stripped from the front, repeatedly. Deliberately excludes "wait", "no",
# "see" and "look" — those carry meaning ("wait, did he just…?" is a good hook).
_LEAD_FILLER = re.compile(
    r"^(?:um+|uh+|erm|mm+|hmm+|oh+|wow+|yo+|hey+|bro|dude|man|"
    r"okay|ok|well|right|so|and|but|anyway|anyways|now|then|next|"
    r"basically|literally|honestly|fr|like|i\s+mean|you\s+know)"
    r"(?:\s*[,!?\s]+|$)", re.I)

# filler dropped wherever it sits — none of these are content words here.
# Replaced with a comma, not a space: it usually sat *between* two clauses, and
# deleting it outright welds them into a run-on ("…in the room I really like…").
_EMBED_FILLER = re.compile(
    r"\s*[,!]*\s*\b(?:wow+|hmm+|mm+|oh+|yo+|hey+|bro|dude|literally|basically|honestly)\b"
    r"\s*[,!]*\s*", re.I)

# "like" is only filler when it is set off, never as the verb
_FILLER_LIKE = re.compile(r"(?:,\s*like\s*[,.]?\s*|\blike\s*,\s*|,\s*like\s*$)", re.I)

# discourse markers that leave a clause hanging off the end of a hook
_TRAILING_FILLER = re.compile(
    r"[,\s]*(?:let'?s\s+just\s+say|i\s+mean|you\s+know|or\s+something|"
    r"something\s+like\s+that|and\s+all|and\s+etc|etc)\s*$", re.I)

_BANNED_PHRASES = (
    "you won't believe", "you'll never believe", "wait for it", "watch till the end",
    "watch until the end", "link in bio", "follow for part", "smash that",
    "drop a like", "let me tell you",
)
# "this is actually crazy" and friends — a claim with no content in it
_BLAND_CLAIM = re.compile(
    r"^(?:this|that|it)\s+(?:is|'s)\s+(?:actually\s+|really\s+|so\s+|very\s+|kinda\s+|"
    r"sorta\s+|super\s+)?(?:crazy|insane|wild|lit|fire|cool|bad|weird|funny|good|big)\b", re.I)

# ---------------------------------------------------------------------------
# words that can never end a clause — a hook that ends on one is cut off
# ---------------------------------------------------------------------------
_DANGLING = frozenset("""
    a an the my your his her their our its
    of to in on at by with for from as into onto about after before while because
    since unless until if than per via versus during through despite without within
    upon toward towards past under above below behind beside beyond among between
    across along inside outside
    and but or nor so yet
    is are am was were be been being do does did have has had can could will would
    should shall may might must not
    very really quite rather almost simply actually just
    some any more most much many less least either neither each every
    what who whom whose which where when how why
""".split())

_PRONOUNS = frozenset("i me my you your he him his she her it its we us our they them their".split())

# a trailing contraction is always an unfinished thought ("…and he's")
_CONTR = re.compile(r"[a-z]+[''](s|m|re|ll|ve|t|d)$", re.I)

# ---------------------------------------------------------------------------
# nouns that want an article — "crazy thing happened" -> "a crazy thing happened"
# ---------------------------------------------------------------------------
_COUNTABLE = frozenset("""
    thing time way lot bit moment second minute hour day week month year game round
    match clip video song track idea problem question answer reason place guy dude
    person kid boy girl man woman team player number record world life job party show
    stream chat lobby server voice face hand eye head back arm leg foot body heart
    mind story joke trick hack bug glitch win loss fail comeback clutch ace kill
    death bomb gun weapon armor shield health hp mana gold cash money dollar point
    score goal run shot throw hit miss combo streak
""".split())

_DETERMINERS = frozenset("""
    a an the this that these those my your his her its our their no every each
    some any both few many much more most
""".split())

_ADJ_SUFFIX = ("ous", "ive", "al", "ic", "ble", "able", "ible", "ful", "less", "y")
_ADJ_EXTRA = frozenset("""
    crazy insane wild actual real true false big small large huge tiny good bad new
    old first last best worst whole full empty open closed clean dirty hot cold
    fast slow high low strong weak happy sad mad glad sure right wrong entire
    complete absolute total straight flat weird strange funny boring amazing
""".split())

# ---------------------------------------------------------------------------
# verb forms — needed to turn a statement into a real question
# ---------------------------------------------------------------------------
_BE = frozenset("is am are was were be been being".split())
_MODALS = frozenset("""
    do does did have has had can could will would should shall may might must
""".split())
_QWORDS = frozenset("what why how who whom whose when where which".split())

# Words that end in -s but are never a verb — "this is the record" read "this"
# as a third-person verb and produced "did thi is the record".
_NOT_VERB = frozenset("this his its us thus hers ours yours its".split())

# Openers that sit in front of a clause without being part of it. "wait, did he
# just wipe the lobby?" is already a question; reading its first word as the
# subject turned it into "did wait, he just wipe…".
_DISCOURSE = frozenset("""
    wait so ok okay hey yo no well look see now then but and anyway
    anyways alright hmm yes yeah
""".split())

_IRREGULAR = {
    "bought": "buy", "brought": "bring", "built": "build", "caught": "catch",
    "chose": "choose", "came": "come", "dealt": "deal", "did": "do", "drank": "drink",
    "drove": "drive", "ate": "eat", "fell": "fall", "felt": "feel", "flew": "fly",
    "froze": "freeze", "got": "get", "gave": "give", "went": "go", "grew": "grow",
    "had": "have", "heard": "hear", "hid": "hide", "hit": "hit", "held": "hold",
    "kept": "keep", "knew": "know", "led": "lead", "left": "leave", "lent": "lend",
    "let": "let", "lost": "lose", "made": "make", "meant": "mean", "met": "meet",
    "paid": "pay", "put": "put", "quit": "quit", "read": "read", "rid": "rid",
    "rang": "ring", "ran": "run", "rose": "rise", "said": "say", "sold": "sell",
    "sent": "send", "shook": "shake", "shot": "shoot", "spoke": "speak",
    "spent": "spend", "stood": "stand", "stole": "steal", "struck": "strike",
    "swept": "sweep", "swam": "swim", "taught": "teach", "told": "tell",
    "thought": "think", "threw": "throw", "took": "take", "understood": "understand",
    "woke": "wake", "wore": "wear", "won": "win", "wrote": "write",
}
# Stems whose base form keeps a silent -e ("wip" + ed = "wiped" -> "wipe").
# Spelling alone cannot tell "wip"->"wipe" from "cap"->"cap", so the common ones
# are listed; anything unlisted falls back to the bare stem, which still reads.
_E_BASE = frozenset("""
    wip typ hyp rat dat not vot stat mat hat nam rac danc grad phas invad amaz prais
    creat imagin lov mov liv sav us ic
""".split())


def _bare(word: str) -> str:
    """Lowercase word with punctuation stripped — for set lookups."""
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _is_adj(word: str) -> bool:
    return word.endswith(_ADJ_SUFFIX) or word in _ADJ_EXTRA


def _ends_dangling(word: str) -> bool:
    w = _bare(word)
    if not w:
        return False
    if w in _DANGLING:
        return True
    # "y'all" is a complete word; every other 'll / 've / 's tail is not
    return w != "y'all" and bool(_CONTR.search(w))


# ---------------------------------------------------------------------------
# repair steps
# ---------------------------------------------------------------------------
def sanitize(text: str) -> str:
    """Make text safe to put in an ASS event line."""
    return (str(text or "").replace("{", "(").replace("}", ")")
            .replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'"))


def _basic_clean(text: str) -> str:
    t = sanitize(text)
    t = re.sub(r"\s+", " ", t).strip().strip("\"'").strip()
    return t


def _strip_filler(text: str) -> str:
    t = text
    for _ in range(4):                       # "so okay um …" can stack
        t2 = _LEAD_FILLER.sub("", t, count=1).strip()
        if t2 == t:
            break
        t = t2
    t = _EMBED_FILLER.sub(", ", t)
    t = _FILLER_LIKE.sub(", ", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,")
    return t


def _drop_trailing_filler(text: str) -> str:
    t = text
    for _ in range(3):
        t2 = _TRAILING_FILLER.sub("", t).strip(" ,")
        if t2 == t:
            break
        t = t2
    return re.sub(r"\s{2,}", " ", t).strip(" ,")


def _collapse_repeats(text: str) -> str:
    """Drop a disfluent restart: "if they, if they can do that" -> the second half."""
    # require whitespace after the comma: "300,000" is one number, not a restart
    parts = [p.strip() for p in re.split(r",\s+", text) if p.strip()]
    if len(parts) < 2:
        return text
    key = lambda s: re.sub(r"[^a-z0-9' ]", "", s.lower()).split()   # ignore punctuation
    out: list[str] = []
    for p in parts:
        if out:
            prev, cur = key(out[-1]), key(p)
            if prev == cur:                               # verbatim repeat
                continue
            # a restart the next part continues: "if they" + "if they can do that"
            if cur and prev and cur[:len(prev)] == prev:
                out.pop()
        out.append(p)
    return ", ".join(out)


def _repair_dangling(text: str) -> str:
    """Cut a hook back to its last complete clause."""
    toks = text.split()
    while len(toks) >= 2:
        # "…summarizing what you" — a wh-word followed by a pronoun is unfinished
        if _bare(toks[-1]) in _PRONOUNS and _bare(toks[-2]) in _QWORDS:
            toks = toks[:-2]
            continue
        if not _ends_dangling(toks[-1]):
            break
        toks.pop()
    # a conjunction is left hanging once the clause after it is gone
    while toks and _bare(toks[-1]) in {"and", "but", "or", "so", "yet"}:
        toks.pop()
    return " ".join(toks).strip(" ,")


# spoken word order that the written form fixes: "what is this card mean" is not
# a question, "what does this card mean" is. Only safe for verbs that take it.
_COPULA_VERB = re.compile(
    r"^(what|who|whom)\s+is\s+(.+?)\s+"
    r"(mean|matter|look\s+like|sound\s+like|feel|smell|taste)\b", re.I)


def _fix_copula(text: str) -> str:
    m = _COPULA_VERB.match(text)
    return f"{m.group(1)} does {m.group(2)} {m.group(3)}" if m else text


def _fix_articles(text: str) -> str:
    """Insert the missing a/an in front of "adjective + singular countable noun"."""
    toks = text.split()
    out: list[str] = []
    for i, tok in enumerate(toks):
        nxt = _bare(toks[i + 1]) if i + 1 < len(toks) else ""
        prev = _bare(toks[i - 1]) if i > 0 else ""
        if _is_adj(_bare(tok)) and nxt in _COUNTABLE and prev not in _DETERMINERS:
            out.append("an" if tok[:1].lower() in "aeiou" else "a")
        out.append(tok)
    return " ".join(out)


_ONES = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
         "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
         "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
         "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90}
_NUMWORD = ("zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
            "thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|"
            "thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|"
            "million|billion")
# A spoken number, optionally hyphenated ("thirty-five") or ranged ("five hundred
# thirty - five hundred ninety"). Hyphens are part of the phrase, not separators.
# The \b matters: without it "nine" matches inside "ninety" and leaves "ty" behind.
_NW = rf"(?:{_NUMWORD})\b"
_NUMPHRASE = re.compile(rf"\b(?:{_NW})(?:[\s-]+(?:and\s+)?(?:{_NW}))*", re.I)


def _spoken_to_int(words: list[str]) -> int | None:
    cur = 0
    seen = False
    for w in words:
        t = _bare(w)
        if t in _ONES:
            cur += _ONES[t]; seen = True
        elif t in _TENS:
            cur += _TENS[t]; seen = True
        elif t == "hundred":
            cur = (cur or 1) * 100; seen = True
        elif t in ("thousand", "million", "billion"):
            cur = max(cur, 1) * {"thousand": 1000, "million": 10 ** 6,
                                 "billion": 10 ** 9}[t]
            seen = True
        elif t == "and":
            continue                       # "one hundred and five"
        else:
            return None
    return cur if seen else None


def _fix_numbers(text: str) -> str:
    """Spell out long spoken numbers as digits: "five hundred thirty - five hundred
    ninety" -> "530-590". A lone small number stays a word — it reads fine in caps."""
    def repl(m: re.Match) -> str:
        whole = m.group(0)
        words = [w for w in re.split(r"[\s-]+", whole.lower()) if w and w != "and"]
        if len(words) < 2:
            return whole
        # whitespace before the hyphen means a range ("five hundred thirty - five
        # hundred ninety"); an unspaced hyphen is a compound ("thirty-five")
        if re.search(r"\s+-", whole):
            sides = re.split(r"\s+-\s*", whole)
            vals = [_spoken_to_int([w for w in re.split(r"[\s-]+", s.lower()) if w])
                    for s in sides]
            if all(v is not None for v in vals):
                return "-".join(str(v) for v in vals)
            return whole
        n = _spoken_to_int(words)
        # 300000 reads as noise on a banner; 300,000 reads as a number
        return f"{n:,}" if n is not None else whole

    return _NUMPHRASE.sub(repl, text)


def base_form(verb: str) -> str:
    """Past / 3rd-person form -> base form, so "did he just wiped" never ships."""
    v = _bare(verb)
    if v in _IRREGULAR:
        return _IRREGULAR[v]
    if v.endswith(("ies", "ied")) and len(v) > 4:
        return v[:-3] + "y"               # flies -> fly, cried -> cry
    if v.endswith("ed"):
        stem = v[:-2]
        if stem in _E_BASE or stem.endswith(("v", "z")):
            return stem + "e"
        # "stopped" -> "stop", but "guessed"/"missed"/"passed" keep their double s
        if (len(stem) >= 3 and stem[-1] == stem[-2] and stem[-1] not in "aeiou"
                and stem[-1] != "s"):
            stem = stem[:-1]
        return stem or v
    if v.endswith(("sses", "shes", "ches", "xes")):
        return v[:-2]
    if v.endswith("s") and not v.endswith("ss"):
        return v[:-1]
    return v


def to_question(sentence: str) -> str | None:
    """Statement -> yes/no question, the way clippers frame a payoff.

    "he just wiped the whole lobby" -> "did he just wipe the whole lobby"
    "this is the new world record"  -> "is this the new world record"
    Returns None when the sentence has no usable verb to invert.
    """
    toks = sentence.split()
    lead = 0                                  # drop a discourse opener
    while lead < 2 and lead < len(toks) and _bare(toks[lead]) in _DISCOURSE:
        lead += 1
    toks = toks[lead:]
    if len(toks) < 3:
        return None
    if _bare(toks[0]) in _QWORDS:
        return None                        # already a wh-question
    vi = None
    for i, tok in enumerate(toks):
        b = _bare(tok)
        if b in _BE or b in _MODALS or b in _IRREGULAR:
            vi = i
            break
        # a -s/-ed word only counts as a verb once there is a subject in front of it
        if (i >= 1 and b not in _NOT_VERB and len(b) > 3
                and (b.endswith("ed") or b.endswith("ies") or b.endswith("ied")
                     or (b.endswith("s") and not b.endswith("ss")))):
            vi = i
            break
    if vi is None:
        return None
    verb = toks[vi]
    head, rest = toks[:vi], toks[vi:]
    if _bare(verb) in _BE or _bare(verb) in _MODALS:
        # move the auxiliary to the front and the subject behind it:
        # "this is the record" -> "is this the record", "he can cook" -> "can he cook"
        out = " ".join([verb] + head + rest[1:])
    else:
        # lexical verb: front "did" and base the verb
        out = " ".join(["did"] + head + [base_form(verb)] + rest[1:])
    # The words we generate are lowercased, so an all-caps hook would come back
    # half-shouted ("did ONE DECK JUST become THREE SACKS"). Keep one casing.
    alpha = [w for w in sentence.split() if w.isalpha()]
    return out.upper() if alpha and all(w.isupper() for w in alpha) else out


def _fix_punctuation(text: str) -> str:
    return re.sub(r"[.,!?]+$", "", text.strip())


def _is_question(text: str) -> bool:
    """A question needs a wh-word first, or an auxiliary *before* the subject.

    "you have to choose the cards" contains an auxiliary but no inversion, so it
    is a statement — an earlier check looked at the first two tokens and called
    every sentence with "have" in it a question.
    """
    toks = text.split()
    i = 0
    while i < 2 and i < len(toks) and _bare(toks[i]) in _DISCOURSE:
        i += 1                                # "wait, did he just …?"
    if i >= len(toks):
        return False
    first = _bare(toks[i])
    return first in _QWORDS or first in _BE or first in _MODALS


def _has_punch(text: str) -> bool:
    if any(ch.isdigit() for ch in text):
        return True
    from .captions import _PUNCH_WORDS          # the same list the colour picker uses
    return any(_bare(w) in _PUNCH_WORDS for w in text.lower().split())


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def polish(text: str) -> str:
    """Repair a hook end to end. Returns "" when nothing hook-worthy survives."""
    t = _basic_clean(text)
    if not t:
        return ""
    # remember the intended terminator before the repair steps strip it
    if t.endswith("?!") or t.endswith("!?"):
        wanted = "?!"
    elif t.endswith("??"):
        wanted = "??"
    elif t.endswith("?"):
        wanted = "?"
    elif t.endswith("!"):
        wanted = "!"
    else:
        wanted = ""

    t = _strip_filler(t)
    t = _collapse_repeats(t)
    t = _repair_dangling(t)
    t = _drop_trailing_filler(t)          # a repair can expose a new hanging tail
    t = _repair_dangling(t)
    t = _fix_copula(t)
    t = _fix_numbers(t)
    t = _fix_articles(t)
    t = _fix_punctuation(t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,")
    # a repaired hook that lost too much is not a hook any more
    if len(t.split()) < MIN_WORDS or len(t) < 12:
        return ""

    if wanted:
        # a "?" on a statement is a defect, not a style: either make it a real
        # question or make it the bold claim it already is
        if _is_question(t):
            return t + wanted
        q = _fix_punctuation(to_question(t) or "")
        if len(q.split()) >= MIN_WORDS and len(q) >= 12:
            return q + "?"
        return t + "!"
    return t


def problems(text: str) -> list[str]:
    """Human-readable defects still present after polish — for the gate and the UI."""
    out: list[str] = []
    t = text.strip()
    low = t.lower()
    if not t:
        return ["empty"]
    if len(t.split()) < MIN_WORDS:
        out.append("too few words")
    if len(t) > MAX_CHARS:
        out.append(f"too long ({len(t)} chars)")
    for phrase in _BANNED_PHRASES:
        if phrase in low:
            out.append(f"filler phrase: {phrase!r}")
    if _BLAND_CLAIM.match(t):
        out.append("blanket claim with no content")
    if re.search(r"\b(\w+),\s*\1\b", low):
        out.append("disfluency left in")
    if t and _ends_dangling(t.split()[-1]):
        out.append("ends mid-clause")
    if t.endswith(".") and not t.endswith(".."):
        out.append("trailing full stop")
    if (t.endswith("?") or t.endswith("!!") or t.endswith("??")) and not _is_question(t):
        out.append("question mark on a statement")
    return out


def is_hooky(text: str) -> bool:
    """True when the text is worth burning: a question or a bold claim, clean."""
    t = polish(text)
    if not t or problems(t):
        return False
    return _is_question(t) or _has_punch(t)


def compose_hook(transcript: str) -> str:
    """Last-resort hook built from the transcript's own content, guaranteed grammatical.

    The old fallback echoed a transcript sentence verbatim, which is how
    truncated, disfluent banners reached the video. This picks the punchiest
    complete clause and reframes it as a question the clip pays off — or, when
    no clause survives, falls back to a frame that asserts nothing and cannot be
    ungrammatical.
    """
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", str(transcript or "")) if s.strip()]
    best, best_score = "", -1e9
    for s in sents:
        cand = polish(s)
        if not cand:
            continue
        w = len(cand.split())
        if not (3 <= w <= 12):
            continue
        score = 2 * len(re.findall(
            r"\b(broke|record|insane|crazy|clutch|won|lost|died|kill|kills|never|"
            r"nobody|everyone|secret|caught|found|finally|wiped|unreal|impossible)\b",
            cand, re.I))
        score += sum(ch.isdigit() for ch in cand)
        score -= 0.1 * abs(w - 7)
        if score > best_score:
            best_score, best = score, cand
    if best:
        # the banner is uppercased at render time, so store the hook the way the
        # model's hooks are stored: lowercase opening, proper nouns left alone
        q = to_question(best[0].lower() + best[1:])
        if q:
            q = polish(q)
            if q and not problems(q):
                return q
    return "DID THAT JUST HAPPEN?"