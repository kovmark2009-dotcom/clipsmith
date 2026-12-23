"""Clipping-campaign boards and campaign briefs.

Two public pages, no account and no key needed:

* ``rasaltechsolutions.com/clipping-campaigns/<board>`` — Content Rewards
  campaigns ranked for clippers (rate per 1K views, unpaid budget, how many
  clippers are already in it, freshness). Rebuilt hourly. Free boards: overall,
  gaming and streamers/creator; the full directory is their paid product, so we
  read the free board only and always link back to the source.
* ``contentrewards.com/c/campaigns/<uuid>`` — one campaign's brief: rate, budget,
  platforms, min/max payout, the creator requirements and the rules the seller
  approves against.

Both are plain HTML, so this is stdlib urllib + a little text parsing. Results are
cached on disk (the boards only change hourly), and nothing here is fetched unless
you open the Campaigns tab — ClipSmith works fine without it.
"""
from __future__ import annotations

import html as _html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://rasaltechsolutions.com"
BOARDS = {
    "overall": f"{BASE}/tools/content-rewards-campaigns",
    "gaming": f"{BASE}/clipping-campaigns/gaming",
    "streamers": f"{BASE}/clipping-campaigns/streamers",
}
# the boards rebuild hourly; there is no point asking more often than that
TTL = 3600.0
_UA = "ClipSmith/0.1 (local clipping tool; reads the public board)"

_MONEY = re.compile(r"^\$[\d,.]+\s*[KkMm]?$")
_INT = re.compile(r"^\d{1,5}$")
# platform names appear as their own line in a campaign's rate table
_PLATFORMS = {"TikTok", "Instagram", "YouTube", "YouTube Shorts", "Facebook", "X",
              "Twitch", "Kick", "Snapchat", "Threads", "Reddit"}


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA,
                                               "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def _lines(page: str) -> list[str]:
    """Visible text of a page, one line per element."""
    page = re.sub(r"<(script|style|svg)\b.*?</\1>", " ", page, flags=re.S | re.I)
    txt = _html.unescape(re.sub(r"<[^>]+>", "\n", page))
    return [re.sub(r"\s+", " ", l).strip() for l in txt.splitlines() if l.strip()]


def _money(s: str) -> float | None:
    """'$1.7K' → 1700.0, '$3.00' → 3.0, '$20,000+' → 20000.0."""
    if not s.startswith("$"):
        return None
    s = s[1:].replace(",", "").rstrip("+")
    mult = 1.0
    if s and s[-1] in "KkMm":
        mult = {"k": 1e3, "m": 1e6}[s[-1].lower()]
        s = s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return None


def _campaign_links(page: str) -> dict[str, str]:
    """name → live campaign url, from the page's schema.org ItemList."""
    out: dict[str, str] = {}
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>',
                         page, re.S | re.I):
        try:
            data = json.loads(_html.unescape(m.group(1)))
        except Exception:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if node.get("@type") == "ListItem" and isinstance(node.get("name"), str) \
                        and isinstance(node.get("url"), str) and "campaign" in node["url"]:
                    out.setdefault(node["name"].strip(), node["url"])
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
    return out


def _stats(lines: list[str]) -> dict:
    """The stat tiles above the table: '53 / live campaigns', '$97K / unpaid budget'."""
    want = {"live campaigns": "live", "median per 1K views": "median_per_1k",
            "highest per 1K views": "highest_per_1k", "unpaid budget": "unpaid",
            "accepting clips": "live"}
    out: dict[str, float] = {}
    for i, l in enumerate(lines[:-1]):
        label = lines[i + 1].lower().rstrip(":")
        for key, name in want.items():
            if label.startswith(key) and name not in out:
                val = _money(l) if l.startswith("$") else (float(l) if _INT.match(l) else None)
                if val is not None:
                    out[name] = val
    return out


def parse_board(page: str) -> dict:
    """Ranked rows + the summary tiles from one board page."""
    lines = _lines(page)
    links = _campaign_links(page)

    updated = ""
    for l in lines:
        m = re.search(r"updated\s+((?:\d{1,2}\s+\w{3}\s+\d{4}|\d{4}-\d\d-\d\d).*)$", l, re.I)
        if m:
            updated = m.group(1).strip()
            break
    if not updated:
        m = next((re.search(r"updated\s+(\S.*)$", l, re.I) for l in lines
                  if re.search(r"updated\s+\S", l, re.I)), None)
        updated = m.group(1).strip() if m else ""

    intro = next((l for l in lines
                  if re.search(r"campaigns are accepting clips", l, re.I)), "")

    # the table header tells us which columns this board shows: a niche board ends
    # with "Per clipper" (rate, /1K, left, clippers, per-clipper), the overall board
    # ends with "Score" (rate, left, clippers, score)
    try:
        h = lines.index("Campaign")
    except ValueError:
        h = -1
    header = " ".join(lines[h:h + 8]).lower() if h >= 0 else ""
    per_clipper = "per clipper" in header
    scored = "score" in header
    nfields = 5 if per_clipper else 4

    rows: list[dict] = []
    i = h + 1 if h >= 0 else 0
    while i < len(lines) - 3:
        if not _INT.match(lines[i]) or int(lines[i]) != len(rows) + 1:
            i += 1
            continue
        name, meta = lines[i + 1], lines[i + 2]
        fields = lines[i + 3:i + 3 + nfields]
        if len(fields) < nfields or not fields[0].startswith("$"):
            i += 1
            continue
        if per_clipper and fields[1] != "/1K":
            i += 1
            continue

        funder, niche, platforms = name, "", ""
        if " · " in meta:
            bits = [b.strip() for b in meta.split(" · ")]
            funder = bits[0]
            if len(bits) > 2:
                niche = bits[1]
                platforms = bits[2]
        elif meta and not meta.startswith("$"):
            funder = meta

        if per_clipper:      # $rate | /1K | $left | clippers | $per-clipper
            rate, left, clippers, extra = fields[0], fields[2], fields[3], fields[4]
        else:                # $rate | $left | clippers | score
            rate, left, clippers, extra = fields[0], fields[1], fields[2], fields[3]
        if not _INT.match(clippers):
            i += 1
            continue

        row = {
            "rank": int(lines[i]),
            "name": name,
            "funder": funder,
            "niche": niche,
            "platforms": [p.strip() for p in platforms.split(",") if p.strip()],
            "pays_per_1k": _money(rate),
            "budget_left": _money(left),
            "clippers": int(clippers),
            "url": links.get(name.strip(), ""),
        }
        if per_clipper:
            row["per_clipper"] = _money(extra)
        elif re.match(r"^\d{1,3}(\.\d)?$", extra):
            row["score"] = float(extra)
        rows.append(row)
        i += 3 + nfields

    return {"updated": updated, "intro": intro, "stats": _stats(lines), "rows": rows}


def parse_brief(page: str) -> dict:
    """One campaign's public brief: what it pays, where, and what it approves against."""
    lines = _lines(page)
    out: dict = {"rules": [], "requirements": ""}

    title = next((l for l in lines if re.search(r"Earn \$[\d.]+ per 1K", l)), "")
    out["title"] = title or (lines[0] if lines else "")

    def put(key: str, value) -> None:
        """Record a field the first time we find a real value for it."""
        if value is not None and value != "" and out.get(key) is None:
            out[key] = value

    def dollars(span: int, at: int) -> float | None:
        return _money(next((x for x in lines[at:at + span] if x.startswith("$")), ""))

    # one block per platform the campaign pays on:  TikTok / Per 1K views / $3.00 /
    # Min payout / $6.00 / Max payout / $60.00
    rates: list[dict] = []
    for i, l in enumerate(lines):
        if l.strip() in _PLATFORMS and lines[i + 1:i + 2] == ["Per 1K views"]:
            blk = {"platform": l.strip()}
            for j in range(i + 1, min(i + 10, len(lines))):
                low = lines[j].lower().strip(": ")
                if low.startswith("per 1k"):
                    blk["pays_per_1k"] = dollars(3, j + 1)
                elif low.startswith("min payout"):
                    blk["min_payout"] = dollars(4, j + 1)
                elif low.startswith("max payout"):
                    blk["max_payout"] = dollars(4, j + 1)
            rates.append(blk)
    if rates:
        out["rates"] = rates
        out["platforms"] = [r["platform"] for r in rates]
        put("pays_per_1k", rates[0].get("pays_per_1k"))
        put("min_payout", rates[0].get("min_payout"))
        put("max_payout", rates[0].get("max_payout"))

    for i, l in enumerate(lines):
        low = l.lower().strip(": ")
        if low.startswith("per 1k") or low == "cpm":
            put("pays_per_1k", dollars(3, i + 1))
        if low.startswith("min payout"):
            put("min_payout", dollars(4, i + 1))
        if low.startswith("max payout"):
            put("max_payout", dollars(4, i + 1))
        if low == "budget":
            got = [x for x in lines[i + 1:i + 8] if x.startswith("$")]
            if len(got) >= 2:
                put("budget_left", _money(got[0]))
                put("budget_total", _money(got[1]))
        if low.startswith("deadline") and "deadline" not in out:
            put("deadline", " ".join(lines[i + 1:i + 3]))

    for key in ("Creator requirements", "Requirements"):
        idx = next((i for i, l in enumerate(lines) if l.strip().rstrip(":") == key), None)
        if idx is not None:
            para: list[str] = []
            for l in lines[idx + 1:idx + 6]:
                if _INT.match(l) or len(l) < 4:
                    break               # the stats tiles start right after the paragraph
                para.append(l)
            out["requirements"] = " ".join(para)[:1200]
            break

    # The bullet rules a seller approves against ("Vertical 9:16, 10 to 30 seconds.",
    # "Switch on the platform's paid-promotion label.") sit as one unbroken run of
    # short sentences right above the "Creator requirements" heading.
    stop = next((i for i, l in enumerate(lines)
                 if l.strip().rstrip(":") in ("Creator requirements", "Requirements")), None)
    rules: list[str] = []
    if stop is not None:
        k = stop - 1
        while k >= 0 and len(rules) < 20:
            l = lines[k]
            if not (8 < len(l) < 300 and l.endswith(".") and not l.startswith("$")):
                if rules:
                    break
            else:
                rules.append(l)
            k -= 1
        rules.reverse()
    out["rules"] = rules
    return out


# ---------------------------------------------------------------- caching

def _cache_dir(work_dir: Path) -> Path:
    d = Path(work_dir) / "campaigns"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cached(path: Path, refresh: bool, ttl: float, fetch):
    if not refresh and path.exists():
        try:
            hit = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - float(hit.get("_fetched", 0)) < ttl:
                return hit
        except Exception:
            pass
    data = fetch()
    data["_fetched"] = time.time()
    try:
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except Exception:
        pass
    return data


def board(kind: str = "gaming", work_dir: Path | None = None, refresh: bool = False) -> dict:
    """The ranked free board for a niche: 'gaming', 'streamers' or 'overall'."""
    kind = (kind or "gaming").strip().lower()
    if kind not in BOARDS:
        raise ValueError(f"unknown board {kind!r} (want gaming, streamers or overall)")
    url = BOARDS[kind]
    d = _cache_dir(work_dir or Path("work"))
    return _cached(d / f"{kind}.json", refresh, TTL,
                   lambda: dict(parse_board(_get(url)), kind=kind, source=url))


def brief(url: str, work_dir: Path | None = None, refresh: bool = False) -> dict:
    """One campaign's brief, from its contentrewards.com page."""
    host = urllib.parse.urlparse(url).netloc
    if "contentrewards.com" not in host:
        raise ValueError("that is not a Content Rewards campaign link")
    d = _cache_dir(work_dir or Path("work"))
    key = re.sub(r"[^0-9a-zA-Z]+", "-", url)[-60:]
    return _cached(d / f"brief-{key}.json", refresh, 6 * TTL,
                   lambda: dict(parse_brief(_get(url)), url=url))


# ---------------------------------------------------------------- google docs

_DOC_ID = re.compile(r"/d/([A-Za-z0-9_-]{20,})")


def _doc_text(page: str, plain: bool) -> str:
    """The export endpoint hands back plain text; the fallbacks hand back HTML."""
    if plain:
        return page
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I)
    page = re.sub(r"<br\s*/?>|</(?:p|div|li|h[1-6]|tr|table)>", "\n", page, flags=re.I)
    txt = _html.unescape(re.sub(r"<[^>]+>", "", page))
    return re.sub(r"[ \t]+\n", "\n", re.sub(r"\n{3,}", "\n\n", txt))


def fetch_doc(url: str) -> str:
    """The text of a Google Doc shared as "Anyone with the link".

    The export endpoint is the clean one; mobilebasic and pubhtml are what Google
    serves to plain clients, and they come back as HTML. A doc that insists on a
    login fails all three with 401/403 — that is the sharing setting, not a bug,
    and saying so is more use than a generic 502.
    """
    parsed = urllib.parse.urlparse(url or "")
    m = _DOC_ID.search(url or "")
    if not m or parsed.netloc not in ("docs.google.com", "drive.google.com"):
        raise ValueError("that is not a Google Docs link — paste the docs.google.com address")
    did = m.group(1)
    last: Exception | None = None
    for u, plain in ((f"https://docs.google.com/document/d/{did}/export?format=text", True),
                     (f"https://docs.google.com/document/d/{did}/mobilebasic", False),
                     (f"https://docs.google.com/document/d/{did}/pubhtml", False)):
        try:
            text = _doc_text(_get(u), plain)
        except Exception as exc:
            last = exc
            if getattr(exc, "code", None) in (401, 403):
                raise ValueError("Google says that doc is private — open Share on it and "
                                 'set access to "Anyone with the link"') from exc
            continue
        if text.strip():
            return text
        last = ValueError("empty response")
    raise ValueError(f"could not read that doc ({str(last)[:120]}) — check the link and its sharing")
