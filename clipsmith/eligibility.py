"""What a campaign demands, turned into settings a run can actually obey.

A Content Rewards brief says things like "vertical 9:16, 10 to 30 seconds, captions
required, no copyrighted music". Most of that is a knob ClipSmith already has, so it
gets mapped here and the run obeys it. What no knob can cover — the paid-promotion
label, a follower minimum, whose footage it is — is written out as a list for a human
to tick off instead of being quietly dropped.

The local model does the reading when LM Studio is answering. The regex pass under it
handles the plain wording on its own, so a brief still turns into settings when the
model is switched off, and it is what the model's numbers get checked against: a
length that appears nowhere in the text is thrown away rather than obeyed.
"""

from __future__ import annotations

import json
import re

from .util import log

KEYS = ("min_s", "max_s", "vertical", "min_height", "captions", "cta", "mention",
        "hashtags", "hashtags_first", "min_score", "style", "max_clips", "music",
        "wm_url", "wm_pos", "wm_scale", "wm_opacity", "manual", "notes", "ban")

# The seven spots a watermark can sit in, as the render graph spells them.
WM_POSITIONS = ("top_left", "top_center", "top_right", "center",
                "bottom_left", "bottom_center", "bottom_right")

# One unit spelling, longest first so "seconds" is never read as a bare "s".
_UNIT = r"(?P<u>seconds?|secs?|s|min(?:ute)?s?|m)(?![a-z])"
_OPTUNIT = r"(?:secs?|s|mins?|minutes?)?"


def blank() -> dict:
    """Every knob unset. Anything the brief never mentioned stays None, which the
    UI reads as "leave what I already had alone"."""
    return {"min_s": None, "max_s": None, "vertical": None, "min_height": None,
            "captions": None, "cta": "", "mention": "", "hashtags": [],
            "hashtags_first": False, "min_score": None, "style": "", "max_clips": None,
            "music": None, "wm_url": "", "wm_pos": "", "wm_scale": None, "wm_opacity": None,
            "manual": [], "notes": "", "ban": []}


def _mult(m: re.Match) -> int:
    return 60 if m.group("u").startswith("m") else 1


def _length(low: str) -> tuple[int | None, int | None, str]:
    """The seconds a clip has to fall between, and a note when we had to guess."""
    lo = hi = None
    # "10 to 30 seconds", "15-45s", "20–60 sec", "10s to 30s"
    m = re.search(r"(\d{1,3})\s*" + _OPTUNIT + r"\s*(?:-|–|—|~|to|or)\s*(\d{1,3})\s*" + _UNIT, low)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        lo, hi = min(a, b) * _mult(m), max(a, b) * _mult(m)
    if lo is None:
        m = re.search(r"(?:at least|minimum(?: of)?|min(?:imum)? length(?: of)?|"
                      r"no less than|not under|at a minimum of)[^$\n]{0,12}(?<!\d)(\d{1,3})\s*" + _UNIT, low)
        if m:
            lo = int(m.group(1)) * _mult(m)
    if hi is None:
        # The gap between the keyword and the number must not cross a "$": a brief's
        # "MAX PER CLIP $750 / MIN PAYOUT" layout used to read as "750 min" — a
        # 45,000-second clip limit out of two money lines.
        m = re.search(r"(?:no more than|no longer than|not more than|must not exceed|"
                      r"should not exceed|cannot exceed|under|below|less than|up to|"
                      r"max(?:imum)?(?: length)?(?: of)?|cap(?:ped)? at)[^$\n]{0,12}(?<!\d)(\d{1,3})\s*" + _UNIT, low)
        if m:
            hi = int(m.group(1)) * _mult(m)
    note = ""
    if lo is None and hi is None:
        # A bare "30 second clips" is a target, not a bound. Widening it a little is
        # closer to what people mean than either an exact cut or ignoring it. The
        # guards keep money lines out: "$750 / MIN PAYOUT" is not "750 min", and a
        # longer number's tail ("45000") is not a three-digit length either.
        # A "2 seconds" fragment — a hook rule, not a clip length — is not a target;
        # only a plausible length counts, so the first in-range number wins.
        m = next((mm for mm in re.finditer(r"(?<![\d$])(\d{1,3})\s*" + _UNIT, low)
                  if 5 <= int(mm.group(1)) * (60 if mm.group("u").startswith("m") else 1) <= 900), None)
        if m:
            x = int(m.group(1)) * _mult(m)
            lo, hi = max(5, int(x * 0.7)), int(x * 1.35)
            note = f"“{x} seconds” reads as a target, so clips run {lo}–{hi} s."
    return lo, hi, note


_CEILING = r"up to|max(?:imum)?|allowed|less|under|no more|not more|below"


def _height(low: str) -> int | None:
    """The smallest export size they accept, in the same units as the Export quality
    knob — the short side, so a "1080x1920" frame asks for 1080, not 1920. A size
    named as a ceiling ("up to 4k allowed") is not a floor and sets nothing."""
    m = re.search(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", low)
    if m:
        if re.search(_CEILING, low[max(0, m.start() - 18):m.start()]):
            return None
        return min(int(m.group(1)), int(m.group(2)))
    m = re.search(r"(\b4k\b|\b2160\b|\b(?:720|1080|1440)\s*p?\b|\b\d{3,4}\s*p\b)", low)
    if not m:
        return None
    if re.search(_CEILING, low[max(0, m.start() - 18):m.start()]):
        return None
    word = m.group(1)
    return 2160 if word in ("4k", "2160") else int(word.rstrip("p"))


def _aspect(low: str) -> bool | None:
    """True for 9:16. Vertical wins when a brief somehow says both — this tool only
    makes vertical files, so the other reading would be useless anyway."""
    if re.search(r"9\s*[:x×]\s*16|vertical|portrait", low):
        return True
    if re.search(r"16\s*[:x×]\s*9|horizontal|landscape", low):
        return False
    return None


def _captions(low: str) -> bool | None:
    """Only plural "captions"/"subtitles" means on-screen text. A brief saying
    "mention the brand in the caption" means the post's text box, and reading that as
    a demand for burned-in subtitles is how you end up "fixing" a rule that never
    existed."""
    if re.search(r"(?:no|without)\s+(?:burned[- ]in\s+)?(?:captions|subtitles)|"
                 r"(?:captions|subtitles)[^.]{0,24}(?:not allowed|prohibited|forbidden|must not|banned)", low):
        return False
    if re.search(r"burned[- ]in|karaoke|"
                 r"(?:captions|subtitles)[^.]{0,24}(?:required|mandatory|must be|needed|required)|"
                 r"(?:must|required|mandatory)[^.]{0,30}(?:captions|subtitles)", low):
        return True
    return None


def _music(low: str) -> bool | None:
    if re.search(r"(?:no|without)\s+(?:background\s+)?(?:copyrighted\s+|licensed\s+|royalty[- ]free\s+|unlicensed\s+)?music|"
                 r"music[- ]free|music\s*(?:is\s*)?(?:not allowed|prohibited|banned)|"
                 r"(?:do\s+not|don'?t|never)\s+(?:use|add|include|put)\b[^.]{0,24}\bmusic|"
                 r"unlicensed\s+music", low):
        return False
    if re.search(r"(?:background\s+)?music\s+(?:is\s+)?(?:required|mandatory|needed)|"
                 r"must\s+(?:include|use|add)\s+(?:background\s+)?music", low):
        return True
    return None


def _cta(text: str) -> str:
    """The words the clip has to say, when the brief spells them out."""
    m = re.search(r"(?:must|should|has to|needs to|required to)\s+(?:say|include|contain|mention|"
                  r"have|use|end with)\s+(?:the\s+)?(?:words?|phrase|text|line|call[- ]to[- ]action|cta)?"
                  r"\s*[\"'“‘]([^\"'”’]{2,90})[\"'”’]", text, re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"call[- ]to[- ]action[^.\n]{0,24}[:\-]\s*[\"'“‘]?([^\"'”’.\n]{3,90})", text, re.I)
    if m:
        return m.group(1).strip(" .:;-")
    return ""


_STOP = r"(?:in|within|on|with|and|the|their|your|to|at|by|as|for|of|is|must|not|,|\.|;|:)"


def _mention(raw: str) -> str:
    """A brand or name the post has to mention. Not a spoken CTA — this is checked
    against the title and hashtags the clip ships with."""
    m = re.search(r"(?:must|should|has to|needs to|required to)\s+(?:also\s+)?mention\s+"
                  r"[\"'“‘]?([A-Za-z0-9][A-Za-z0-9'&. ]{1,30}?)[\"'”’]?(?=\s*" + _STOP + r"|$)",
                  raw, re.I)
    if not m:
        m = re.search(r"mention of\s+[\"'“‘]?([A-Za-z0-9][A-Za-z0-9'&. ]{1,30}?)[\"'”’]?(?=\s*" + _STOP + r"|$)",
                      raw, re.I)
    return m.group(1).strip(" .,-") if m else ""


_BAN_SPAN = re.compile(r"(?:never|do\s+not|don'?t|must\s+not|avoid|forbidden|not\s+allowed|"
                       r"no)\s+(?:write|use|include|add|say|mention|post|tag|carry)[^.;\n]{0,90}",
                       re.I)


def _ban(low: str) -> list[str]:
    """Words and tags the brief forbids. Only the negative half of a hashtag rule —
    "never write 'AI'", "do not use #smartglasses" — which no positive tag list
    catches, and which is exactly the kind of thing that gets a paid clip denied."""
    out: list[str] = []
    for span in _BAN_SPAN.findall(low):
        for q in re.findall(r"[\"'“‘]([^\"'”’]{2,40})[\"'”’]", span):
            t = q.strip().lower().rstrip(",.;:")
            if t and t not in out:
                out.append(t)
        for h in re.findall(r"#([a-z0-9_\-]{2,30})", span):
            if h not in out:
                out.append(h)
    return out[:12]


def _first_tag(low: str) -> bool:
    """Some campaigns want their tag first in the list, not just present in it.
    Note "(?:hash)?tag", not "(?:has)?tag" — the word is hash+tag, and the sloppier
    group matches "hastag", which nobody writes."""
    return bool(re.search(r"(?:first|1st|leading|initial)\s+(?:#\s*)?(?:hash)?tag|"
                          r"(?:hash)?tag\s*(?:no\.?|number|#)?\s*(?:1|first|1st)\b", low))


# --- the watermark: a picture link plus where it goes ---------------------------------

_URL = re.compile(r"https?://[^\s\"'<>)\]]+")
_IMG_EXT = re.compile(r"\.(?:png|jpe?g|webp|gif|bmp|tiff?)\b", re.I)
_WM_WORDS = re.compile(r"water\s*mark|logo|overlay|brand\s*mark|signage", re.I)

# Corners first, middle edges next, plain center last — "bottom middle" must not
# fall through to "center" just because the word "middle" is in it.
_WM_POS_PATTERNS = (
    ("top_left", r"top[\s\-_]?left|upper[\s\-_]?left|left[\s\-_]?top"),
    ("top_right", r"top[\s\-_]?right|upper[\s\-_]?right|right[\s\-_]?top"),
    ("bottom_left", r"bottom[\s\-_]?left|lower[\s\-_]?left|left[\s\-_]?bottom"),
    ("bottom_right", r"bottom[\s\-_]?right|lower[\s\-_]?right|right[\s\-_]?bottom"),
    ("top_center", r"top[\s\-_](?:center|centre|middle)|upper[\s\-_](?:center|centre|middle)"),
    ("bottom_center", r"bottom[\s\-_](?:center|centre|middle)|(?:center|centre|middle)[\s\-_]?bottom"),
    ("center", r"\bcenter\b|\bcentre\b|\bmiddle\b|mid[\s\-_]?screen|middle of the screen"),
)


def _wm_url(raw: str) -> str:
    """The picture link the brief wants burned in. A link whose path ends in an image
    format is the watermark; a bare link (CDNs often serve without an extension) only
    counts when the wording around it is about the watermark — a brief's own campaign
    link, or a link to its rules page, must never end up stamped on every clip."""
    urls = _URL.findall(raw)
    for u in urls:
        if _IMG_EXT.search(u):
            return u
    for u in urls:
        i = raw.find(u)
        if _WM_WORDS.search(raw[max(0, i - 120):i + len(u) + 120]):
            return u
    return ""


def _wm_pos(low: str) -> str:
    for name, pat in _WM_POS_PATTERNS:
        if re.search(pat, low):
            return name
    return ""


def _wm_scale(low: str) -> int | None:
    """How wide the watermark is, as a percent of the clip width. Only read when the
    brief actually talks about the watermark — "small" elsewhere means nothing here."""
    if not _WM_WORDS.search(low):
        return None
    m = re.search(r"(\d{1,2})\s*%\s*(?:of|in|across)?\s*(?:the\s*)?(?:width|frame|screen|picture|image)", low)
    if not m:
        m = re.search(r"(?:width|wide)\D{0,16}?(\d{1,2})\s*%", low)
    if m:
        return min(40, max(3, int(m.group(1))))
    if re.search(r"\b(?:tiny|small|subtle)\b", low):
        return 8
    if re.search(r"\bmedium\b", low):
        return 12
    if re.search(r"\b(?:large|big|prominent|noticeable)\b", low):
        return 20
    return None


def _wm_opacity(low: str) -> int | None:
    if not _WM_WORDS.search(low):
        return None
    m = re.search(r"(\d{1,3})\s*%\s*(opacity|transparency|transparent)", low)
    if m:
        v = min(100, max(10, int(m.group(1))))
        return 100 - v if "transparen" in m.group(2) else v
    if re.search(r"semi[\s\-]?transparent|faint", low):
        return 60
    if re.search(r"solid|opaque|fully visible", low):
        return 100
    return None


_TAGS = re.compile(r"#([a-z0-9][a-z0-9_\-]{1,30})")
_STYLES = (("gaming", r"game(?:play)?|gaming|stream(?:er)?|twitch|minecraft|fortnite|valorant|"
                       r"roblox|apex|warzone|call of duty|\bcod\b|\bgta\b|league of legends|\blol\b|"
                       r"cs2|counter[- ]strike|helldivers|elden ring|\bfps\b"),
           ("talking", r"talking[- ]head|podcast|interview|vlog|commentary|reaction"))

# Things no setting can satisfy. Kept as wording the brief really uses, so the list
# only says something when the campaign really asked for it.
_MANUAL = (
    (r"paid promotion|branded content|branded-content|disclos|#ad\b|advertis|sponsored|"
     r"partnership with|\bftc\b", "Switch on the paid-promotion / branded-content label when you post it"),
    # A brief asking for OUR watermark is a setting (wm_url); this line is for the
    # other kind — "no watermarks from other apps" — and must not fire on an add.
    (r"(?:no|without|remove|delete|strip|clean|must not|should not|do not|don'?t|"
     r"cannot|can'?t)[^.\n]{0,24}water\s*mark|water\s*marks?[^.\n]{0,24}"
     r"(?:not allowed|prohibited|forbidden|must not|removed?|deleted?|stripped?|"
     r"from another|other app)|tiktok(?:'s)? water\s*mark|other app'?s? water\s*mark",
     "Make sure no watermark from another app is on the file"),
    (r"original|re-?upload|your own (?:content|footage|gameplay|video|cut)|"
     r"not (?:been )?(?:posted|uploaded) before|first upload|uniqueness",
     "The footage has to be yours and not posted anywhere before"),
    (r"\d[\d,.k]*\s*(?:followers|subscribers|subs)|follower (?:minimum|requirement)|"
     r"minimum (?:of )?\d[\d,.k]* followers",
     "Your account has to meet their follower minimum — ClipSmith cannot check that"),
    (r"copyright|licensed? (?:audio|music)|royalty[- ]free|owned music|unlicensed music",
     "Only use audio you have the rights to — leave the music off if you are not sure"),
    (r"(?:must|should|needs to) (?:show|feature|include|contain) (?:the |your |some )?"
     r"(?:product|game|logo|app|gameplay|face|voice|brand)",
     "Something specific has to be on screen — watch the clip before you submit it"),
    (r"eligible countr|only.{0,20}(?:us|uk|eu|english|german)|\b(?:us|uk|eu)\b.{0,16}only|"
     r"language[^.]{0,16}(?:only|require)",
     "Check the campaign's country and language list before you post"),
    (r"\bper day\b|\bdaily\b|posts? (?:a|per) (?:day|week)|\d{1,2}\s*(?:videos?|posts?)\s*(?:a|per)\s*(?:day|week)",
     "They count posts per day — this run only makes the clips, posting is still on you"),
    (r"\bdeadline\b|by (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|ends? on",
     "There is a deadline — check the date on the campaign page"),
    (r"other brand|third[- ]party brand|competitor|mention(?:ing)? (?:any )?other brand",
     "Do not name or show anyone else's brand — they are paying for theirs"),
    (r"\bnsfw\b|18\+|explicit",
     "Nothing explicit, in the clip or on the account posting it"),
    (r"steal|your own cuts|copied (?:post|clip)|posts? taken from other",
     "Your own cuts and your own caption — a post someone else made gets denied"),
    (r"boost|view bot|engagement bot",
     "No boosting of any kind — no reposts, no bought views"),
    (r"relevant to the content|account.{0,30}(?:relevant|niche)|do not collab random",
     "Post only from an account that fits this content — a random one gets it denied"),
    (r"clickbait|mislead",
     "No clickbait caption, and nothing the clip does not actually back up"),
    (r"(?:keep|leave|stay)[^.\n]{0,30}(?:up|live)[^.\n]{0,12}\d+\s*days?|\d+\s*days?\s*(?:up|live)",
     "Keep the post up for the required number of days — pulling it early voids the pay"),
    (r"submit[^.\n]{0,20}(?:via|on|to|through)|whop|submission (?:form|portal|link)|"
     r"paste your (?:link|video|url)",
     "Submit the clip where the campaign says (their portal, not just the post) — "
     "the file alone does not pay"),
    (r"(?:caption|on[- ]screen (?:text|line)|copy)[^.\n]{0,30}(?:verbatim|exactly|"
     r"copied from|from the approved|approved (?:list|caption|line))|"
     r"approved (?:caption|list|line)[^.\n]{0,30}(?:only|verbatim|copy)",
     "Use only their approved captions/lines word for word — writing your own gets rejected"),
    (r"poor (?:audio|video) quality|low quality|quality\s*>?\s*quantity|rushed post",
     "Watch the picture and listen to the audio before you post — they reject sloppy"),
)


def from_text(text: str) -> dict:
    """The reading that needs no model: plain requirement wording in, settings out."""
    raw = re.sub(r"\s+", " ", text or "").strip()
    low = raw.lower()
    r = blank()
    r["min_s"], r["max_s"], r["notes"] = _length(low)
    r["vertical"] = _aspect(low)
    r["min_height"] = _height(low)
    r["captions"] = _captions(low)
    r["music"] = _music(low)
    r["cta"] = _cta(raw)
    r["mention"] = _mention(raw)
    r["hashtags_first"] = _first_tag(low)
    tags: list[str] = []
    for t in _TAGS.findall(low):
        if t not in tags:
            tags.append(t)
    r["hashtags"] = tags[:12]
    r["ban"] = _ban(low)
    for name, pat in _STYLES:
        if re.search(r"\b(?:" + pat + r")\b", low):
            r["style"] = name
            break
    r["manual"] = [msg for pat, msg in _MANUAL if re.search(pat, low)][:12]
    wm_url = _wm_url(raw)
    if wm_url:
        r["wm_url"] = wm_url
        r["wm_pos"] = _wm_pos(low) or "bottom_right"
        r["wm_scale"] = _wm_scale(low)
        r["wm_opacity"] = _wm_opacity(low)
        if not _wm_pos(low):
            r["notes"] = (r["notes"] + " No corner was named for the watermark, "
                          "so it goes bottom-right.").strip()
    # An approval bar measured in engagement is about the post after it goes up, not
    # about the file, so it belongs in the note rather than in the score floor.
    m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*engagement|engagement[^.]{0,24}?(\d+(?:\.\d+)?)\s*%", low)
    if m:
        r["notes"] = (r["notes"] + f" They only approve a post past {m.group(1) or m.group(2)}% engagement.").strip()
    return r


_SYSTEM = """You read a content-reward campaign's posting requirements and turn them into
the settings a clip generator should run with. Answer with one JSON object and exactly
these keys:
  min_s, max_s      clip length in seconds, or null if the text does not say
  vertical          true only if it asks for 9:16 / vertical / portrait, false only if it
                    demands horizontal or landscape — null if it never says
  min_height        the smallest pixel height it accepts: 720, 1080, 1440 or 2160, else null
  captions          true only if on-screen captions or subtitles are required, false if they
                    are banned, else null — "put this in the caption" means the post's text
                    box, not burned-in subtitles, so that is null here
  cta               the words the clip itself has to say or show on screen, "" if none
  mention           a brand or name the post's caption/description/hashtags must contain,
                    "" if none (this is NOT the same as cta)
  hashtags          tags it says must be present, without the #
  hashtags_first    true if it demands one of those tags come first in the list
  ban               words or tags it forbids — "never write X", "do not use #y" —
                    lowercased, without the #, [] if it forbids nothing
  min_score         only if it names a quality bar for the clip, on our own 0-99 scale, else
                    null — an engagement percentage on the posted video is not this
  style             "gaming" for gameplay or streamer clips, "talking" for talking-head or
                    podcast, "" if neither
  max_clips         only if it says how many clips one submission must contain
  music             true if music must be present, false if it must not, else null
  wm_url            the picture link the clip must carry as a watermark: an http(s) link
                    that appears in the text, usually ending in an image format. "" if
                    the text gives no picture link, or only forbids watermarks — a link
                    to the campaign page or its rules is NOT this
  wm_pos            where the watermark goes: one of top_left, top_center, top_right,
                    center, bottom_left, bottom_center, bottom_right — from phrases like
                    "top right corner" or "bottom left". "" when there is no wm_url
  wm_scale          the watermark's width as a percent of the clip width, 3 to 40, null
                    if the text does not say ("small" reads as 8, "medium" as 12,
                    "large" as 20)
  wm_opacity        its opacity as a percent, 10 to 100, null if the text does not say
  manual            every requirement a machine cannot set for you, as short instructions to
                    a human: disclosure labels, account and follower rules, rights to the
                    audio, what must be visible, other brands, stealing, boosting, posting
                    quotas, deadlines
  notes             one line for anything important that fits none of the above, including
                    any approval bar measured in views or engagement
Never invent a number that is not in the text. Use null, "" or [] rather than guessing."""


def _stated(text: str, value: int) -> bool:
    """Is this number actually in the text — as itself, as minutes, or as "4K"?"""
    nums = {int(x) for x in re.findall(r"\d+", text)}
    if value in nums or (value % 60 == 0 and value // 60 in nums):
        return True
    return value == 2160 and bool(re.search(r"\b4k\b|uhd", text, re.I))


def _flag(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "yes", "required", "mandatory", "needed"):
            return True
        if s in ("false", "no", "not required", "banned", "forbidden"):
            return False
    return None


def _coerce(got: Any, source: str | None = None) -> dict:
    """Keep only what is a real value of the right kind. With ``source`` text, numbers
    that appear nowhere in it are dropped — a model that invents "30 seconds" from a
    brief that never said it must not steer the run."""
    if not isinstance(got, dict):
        raise ValueError("the model did not answer with an object")
    r = blank()

    def num(key: str, lo: int, hi: int) -> None:
        try:
            v = int(float(got.get(key)))
        except (TypeError, ValueError):
            return
        if lo <= v <= hi and (source is None or _stated(source, v)):
            r[key] = v

    num("min_s", 3, 900)
    num("max_s", 3, 900)
    num("min_score", 1, 99)
    num("max_clips", 1, 12)
    try:
        h = int(float(got.get("min_height")))
    except (TypeError, ValueError):
        h = 0
    if 240 <= h <= 2160 and (source is None or _stated(source, h)):
        r["min_height"] = h
    # A model that answers false for "the brief never said" is worse than one that
    # answers null: false on vertical or captions stops the run outright. Believe a no
    # only when the wording actually talks about that subject.
    def flag(key: str, topic: str) -> bool | None:
        v = _flag(got.get(key))
        if v is not None and source is not None and not re.search(topic, source, re.I):
            return None
        return v

    r["vertical"] = flag("vertical", r"9\s*[:x×]\s*16|vertical|portrait|16\s*[:x×]\s*9|horizontal|landscape|aspect")
    r["captions"] = flag("captions", r"caption|subtitle|burned[- ]in|karaoke|on[- ]screen text")
    r["music"] = flag("music", r"music|audio|soundtrack|song")
    cta = got.get("cta")
    r["cta"] = cta.strip()[:90] if isinstance(cta, str) else ""
    men = got.get("mention")
    r["mention"] = men.strip()[:60] if isinstance(men, str) else ""
    r["hashtags_first"] = bool(_flag(got.get("hashtags_first")))
    tags = got.get("hashtags")
    r["hashtags"] = [t.lstrip("#").lower() for t in tags
                     if isinstance(t, str) and t.strip("#")][:12] if isinstance(tags, list) else []
    ban = got.get("ban")
    ban = [b.strip().lower().lstrip("#")[:40] for b in ban
           if isinstance(b, str) and b.strip()][:12] if isinstance(ban, list) else []
    if source is not None:                     # a banned word the brief never wrote is
        low_src = source.lower()               # the model inventing one, not a rule
        ban = [b for b in ban if b in low_src]
    r["ban"] = ban
    style = got.get("style")
    r["style"] = style if isinstance(style, str) and style in ("gaming", "talking") else ""
    man = got.get("manual")
    r["manual"] = [m.strip()[:200] for m in man if isinstance(m, str) and m.strip()][:12] \
        if isinstance(man, list) else []
    notes = got.get("notes")
    r["notes"] = notes.strip()[:300] if isinstance(notes, str) else ""
    # The link must be one the brief actually wrote — a model that invents a logo URL
    # is worse than one that admits there is none.
    wm_url = got.get("wm_url")
    wm_url = wm_url.strip() if isinstance(wm_url, str) else ""
    if wm_url and (source is None or wm_url not in source):
        wm_url = ""
    r["wm_url"] = wm_url
    pos = got.get("wm_pos")
    pos = pos.strip().lower() if isinstance(pos, str) else ""
    r["wm_pos"] = pos if (pos in WM_POSITIONS and wm_url) else ""
    num("wm_scale", 3, 40)
    num("wm_opacity", 10, 100)
    return r


def _objects(text: str) -> list[dict]:
    """Every balanced ``{...}`` that parses, in the order it appears."""
    out: list[dict] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth, in_str, esc, j = 0, False, False, i
        while j < n:
            ch = text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= n:
            break
        try:
            got = json.loads(text[i:j + 1])
            if isinstance(got, dict):
                out.append(got)
        except ValueError:
            pass
        i = j + 1          # anything nested inside was already parsed with it
    return out


def _answer(raw: str) -> dict:
    """The model's answer, not its working-out. A model that thinks out loud puts the
    object last, so read the candidates backwards and take the first one that looks
    like ours — grabbing the first JSON in the text picks up whatever it mentioned on
    the way ("#SourJacksPartner", say) and answers with that instead."""
    from .llm import _strip_thinking

    objs = _objects(_strip_thinking(raw or ""))
    for got in reversed(objs):
        if any(k in got for k in KEYS):
            return got
    if objs:
        return objs[-1]
    raise ValueError("the answer held no JSON object")


def ask_model(text: str, cfg) -> dict:
    """Read the requirements with the local model. Raises if LM Studio is not there."""
    from .llm import LLM

    llm = LLM(cfg)
    sys = _SYSTEM + "\nWork it out silently. Reply with the JSON object and nothing else."
    raw = llm.chat(sys, text[:6000], temperature=0.1, max_tokens=3000)
    try:
        got = _answer(raw)
    except ValueError as first:
        # Long briefs tempt a running answer; one blunt retry usually stops it.
        log.info("campaign rules: no object in the first answer (%s), asking again", first)
        raw = llm.chat(sys, "Reply with only the JSON object for these requirements, "
                            "no analysis:\n\n" + text[:6000], temperature=0.0, max_tokens=2000)
        got = _answer(raw)
    return _coerce(got, source=text)


def resolve(text: str, cfg) -> dict:
    """Requirement text in, the settings to run with out — model first, wording second."""
    base = from_text(text)
    try:
        got = ask_model(text, cfg)
    except Exception as exc:  # any of: no server, no model, bad JSON
        log.info("campaign rules: read from the wording alone (%s)", str(exc)[:140])
        return {"rules": base, "source": "text",
                "why": "read straight from the wording — your local model was not answering"}
    rules = {k: (got[k] if got[k] not in (None, "", []) else base[k]) for k in KEYS}
    # A flag that defaults to False never "wins" by being said last, so this one is the
    # two readings agreeing rather than the model's last word.
    rules["hashtags_first"] = bool(base["hashtags_first"] or got["hashtags_first"])
    # The two lists add up instead of overwriting: the wording pass knows the stock
    # phrases, the model catches whatever was phrased some other way.
    rules["manual"] = list(dict.fromkeys(base["manual"] + got["manual"]))[:14]
    rules["notes"] = " ".join(x for x in (base["notes"], got["notes"]) if x)[:400]
    # A link without a named corner still burns in — bottom-right is where channel
    # logos sit, and saying nothing beats dropping the watermark over it.
    if rules["wm_url"] and not rules["wm_pos"]:
        rules["wm_pos"] = "bottom_right"
    return {"rules": rules, "source": "model", "why": ""}
