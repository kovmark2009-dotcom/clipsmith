"""Twitch VOD chat as a hype signal — msgs/sec + emote/hype-word density in 5 s bins.

Gaming clippers (Eklipse, VPE, Outplayed) key off chat velocity: a spike in
messages/sec and Pog-spam is the single strongest "something just happened"
signal for stream VODs. We read VOD chat from Twitch's public GraphQL endpoint
(the same persisted query the open-source chat downloaders use).

Entirely optional: any failure returns None and the pipeline just runs without
the chat signal.
"""

from __future__ import annotations

import json
import re
import urllib.request

from .util import log

GQL_URL = "https://gql.twitch.tv/gql"
_CLIENT_ID = "kd1unb4b3q4t58fwlpcbzcbnm76a8fp"  # public client id used by chat downloaders
_HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"  # VideoCommentsByOffsetOrCursor

BIN = 5.0          # seconds per hype bin
MAX_MINUTES = 45.0  # never read more than this much chat for one job
MAX_PAGES = 400
MAX_MSGS_PER_BIN = 6  # sample messages kept per bin for the on-screen chat overlay

_VOD_RE = re.compile(r"twitch\.tv/(?:videos|clip)/(\d+)", re.I)
_HYPE_RE = re.compile(
    r"\b(pog+|pogchamp|kreygasm|kekw+|kekw+|lol+l*|lmao+|haha+|jeez|woah+|whoa+|omg|wtf|"
    r"no way|noooo+|lets go|let'?s go|insane|crazy|clutch|ggs?|monkaS?|pepega|Kappa|"
    r"widepeepoHappy|peepoHappy|catJAM|bleedpurp|nitro|W+$|L+$|nuts|bonkers|sick|GOAT)\b",
    re.I,
)


def vod_id(url: str) -> str | None:
    m = _VOD_RE.search(url or "")
    return m.group(1) if m else None


def _clean_msg(text: str) -> str:
    """Overlay-worthy message text, or '' to drop it."""
    t = re.sub(r"\s+", " ", text or "").strip()
    if len(t) < 2 or len(t) > 64 or "http" in t or t.startswith("@"):
        return ""
    return t


def _comments(variables: dict) -> dict:
    body = json.dumps([{
        "operationName": "VideoCommentsByOffsetOrCursor",
        "variables": variables,
        "extensions": {"persistedQuery": {"version": 1, "sha256Hash": _HASH}},
    }]).encode()
    req = urllib.request.Request(GQL_URL, data=body, headers={
        "Content-Type": "text/plain;charset=UTF-8", "Client-ID": _CLIENT_ID})
    with urllib.request.urlopen(req, timeout=30) as resp:
        out = json.load(resp)[0]
    if "data" not in out:
        raise RuntimeError(str(out.get("errors"))[:150])
    return out["data"]["video"].get("comments") or {}


def fetch_hype(url: str, t0: float, t1: float, job=None) -> dict | None:
    """Chat hype bins for [t0, t1] in VOD seconds -> {"bin","start","msgs","hype"} or None."""
    vid = vod_id(url)
    if not vid:
        return None
    t0, t1 = max(0.0, float(t0)), float(t1)
    if t1 - t0 > MAX_MINUTES * 60:
        t1 = t0 + MAX_MINUTES * 60

    counts: dict[int, list[int]] = {}
    variables: dict = {"videoID": vid, "contentOffsetSeconds": int(max(0.0, t0 - 30))}
    pages = done = 0
    while not done and pages < MAX_PAGES:
        try:
            comments = _comments(variables)
        except Exception as exc:
            log.warning("chat fetch stopped after %d pages: %s", pages, str(exc)[:150])
            break
        edges = comments.get("edges") or []
        if not edges:
            break
        for edge in edges:
            node = edge.get("node") or {}
            off = node.get("contentOffsetSeconds")
            if off is None:
                continue
            if off > t1:
                done = True
                break
            if off < t0:
                continue
            frags = (node.get("message") or {}).get("fragments") or []
            text = "".join(f.get("text", "") for f in frags)
            b = int((off - t0) / BIN)
            cell = counts.setdefault(b, [0, 0, []])
            cell[0] += 1
            if _HYPE_RE.search(text):
                cell[1] += 1
            if len(cell[2]) < MAX_MSGS_PER_BIN:
                msg = _clean_msg(text)
                if msg:
                    cell[2].append(msg)
        pages += 1
        if job and pages % 15 == 0:
            job.emit("transcribe", 0.06, f"reading VOD chat… {pages} pages")
        if not (comments.get("pageInfo") or {}).get("hasNextPage"):
            break
        variables = {"videoID": vid, "cursor": edges[-1]["cursor"]}

    n_bins = max(1, int((t1 - t0) / BIN) + 1)
    empty = [0, 0, []]
    msgs = [counts.get(i, empty)[0] for i in range(n_bins)]
    hype = [counts.get(i, empty)[1] for i in range(n_bins)]
    texts = [counts.get(i, empty)[2] for i in range(n_bins)]
    total = sum(msgs)
    if total < 20:  # dead chat or sub-only VOD — signal useless
        log.info("chat: only %d messages in window — chat signal disabled", total)
        return None
    log.info("chat: %d messages over %d pages (%.0f msg/s avg)", total, pages, total / max(1.0, t1 - t0))
    return {"bin": BIN, "start": t0, "msgs": msgs, "hype": hype, "texts": texts}
