"""Live mode: watch a live Twitch channel's chat and mark its hype spikes.

We connect to Twitch chat anonymously (a `justinfan` login — no account, no
OAuth), timestamp every message, and score each short bin by message-rate +
hype-emote density against the stream's OWN rolling baseline. When chat goes off
we record the window.

Two ways to turn those windows into clips:
* **auto-clip** — `liverec.Recorder` records the live video alongside the chat, so
  each spike is cut (and rendered) seconds after chat calms down. No VOD needed.
* **VOD mode** — after the stream, run the normal pipeline on the VOD with
  `--spikes live.json` and it clips exactly those moments.

Caveats worth knowing: anonymous IRC is rate-limited on very large channels
(10k+ viewers) so you may see a sampled subset of chat; and spike times are
seconds-since-the-watcher-started, so in VOD mode start `watch` at (or note your
offset from) the stream start so they line up with VOD time.
"""

from __future__ import annotations

import random
import re
import socket
import statistics
import time
from pathlib import Path

from .chat import _HYPE_RE, _clean_msg
from .util import fmt_clock, log, save_json

IRC_HOST = "irc.chat.twitch.tv"
IRC_PORT = 6667
_PRIVMSG_RE = re.compile(r"^:[a-z0-9_]{4,25}![a-z0-9_]+@.*\.twitch\.tv PRIVMSG #([a-z0-9_]+) :(.*)$",
                         re.I)

BIN_S = 2.0          # seconds per live hype bin
MIN_LEN = 8.0        # shortest spike window we'll emit (s)
PAD = 5.0            # pad each side of a spike (s)


def _connect(channel: str) -> socket.socket:
    nick = f"justinfan{random.randint(10000, 99999)}"
    sock = socket.create_connection((IRC_HOST, IRC_PORT), timeout=10)
    sock.sendall(f"NICK {nick}\r\n".encode())
    sock.sendall(f"JOIN #{channel}\r\n".encode())
    log.info("connected to %s as %s, joined #%s", IRC_HOST, nick, channel)
    return sock


def detect_spikes(bins: dict[int, list], bin_s: float = BIN_S,
                  min_len: float = MIN_LEN, pad: float = PAD, top: int = 12) -> list[dict]:
    """bins: {idx: [count, hype, texts]} -> spike windows sorted by peak heat."""
    if len(bins) < 5:
        return []
    maxb = max(bins)
    heat = [bins.get(i, [0, 0, []])[0] + 4.0 * bins.get(i, [0, 0, []])[1]
            for i in range(maxb + 1)]
    base = statistics.median(heat)
    thresh = max(3.0 * base, 6.0)          # 3× the stream's own median, floor of 6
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
    out: list[dict] = []
    for i0, i1, pk in runs[:top]:
        t0 = max(0.0, i0 * bin_s - pad)
        t1 = (i1 + 1) * bin_s + pad
        if t1 - t0 < min_len:
            t1 = t0 + min_len
        out.append({"t0": round(t0, 1), "t1": round(t1, 1), "peak": round(pk, 1),
                    # the un-padded run: when chat was actually going off. Auto-clip
                    # measures its pre/post roll from these, not from the padded ones.
                    "raw0": round(i0 * bin_s, 1), "raw1": round((i1 + 1) * bin_s, 1),
                    "msgs": sum(bins.get(i, [0, 0, []])[0] for i in range(i0, i1 + 1)),
                    "hype": sum(bins.get(i, [0, 0, []])[1] for i in range(i0, i1 + 1))})
    return out


def watch_tiktok_chat(unique_id: str, minutes: float = 60.0,
                      report_every: float = 5.0, top: int = 12, on_spike=None,
                      on_progress=None, on_stream_url=None, should_stop=None,
                      settle: float = 6.0, state: dict | None = None,
                      sessionid: str = "", idc: str = "") -> dict:
    """The same spike machinery as ``watch`` for TikTok live chat, which has no
    IRC: messages arrive over the guest WebSocket that TikTokLive reverse-engineers
    — an anonymous viewer connection, no TikTok account involved. When the feed
    cannot connect (room offline, TikTok changed something) the result carries an
    ``error`` and the caller keeps whatever else it was doing."""
    import asyncio

    from TikTokLive import TikTokLiveClient
    from TikTokLive.events import CommentEvent, ConnectEvent

    class _Stop(Exception):
        pass

    t0 = time.time()
    bins: dict[int, list] = {}
    if state is not None:
        state.update({"bins": bins, "bin_s": BIN_S, "t_start": t0})
    total = 0
    spikes: list[dict] = []
    reported: set[int] = set()
    last_report = 0.0
    error = ""

    async def _drive():
        nonlocal total, error
        connected = asyncio.Event()

        def _attach(client):
            @client.on(CommentEvent)
            async def _chat(event):
                nonlocal total
                text = ""
                for attr in ("comment", "content", "default_comment_text", "text"):
                    v = getattr(event, attr, None)
                    if isinstance(v, str) and v.strip():
                        text = v
                        break
                if not text:
                    return
                cell = bins.setdefault(int((time.time() - t0) / BIN_S), [0, 0, []])
                cell[0] += 1
                total += 1
                if _HYPE_RE.search(text):
                    cell[1] += 1
                if len(cell[2]) < 6:
                    cm = _clean_msg(text)
                    if cm:
                        cell[2].append(cm)

            @client.on(ConnectEvent)
            async def _hello(_event):
                log.info("tiktok chat: connected to %s", unique_id)
                connected.set()
                if on_stream_url:
                    asyncio.create_task(_publish_url(client))

            async def _publish_url(cl):
                # the room info lands a beat after connect and carries the signed
                # playlist URLs — the one thing yt-dlp's HTTP check keeps getting
                # wrong. stream_url is a nested object: hls_pull_url is the m3u8
                # the recorder wants, flv_pull_url a quality-keyed dict as backup.
                await asyncio.sleep(3)
                info = getattr(cl, "room_info", None) or {}
                url = _pull_url(info if isinstance(info, dict) else {})
                if url:
                    log.info("tiktok: stream url published to the recorder")
                    try:
                        on_stream_url(url)
                    except Exception as exc:
                        log.warning("tiktok: could not hand the url over: %s",
                                    str(exc)[:120])

        # Guest first: that path is the one that normally works, and TikTok's
        # authenticated WebSocket gets BLOCKED outright when a session cookie is
        # flagged — so login is the fallback for age-restricted rooms, never the
        # default. A guest failure that mentions age retries with the session.
        attempts = [TikTokLiveClient(unique_id)]
        if sessionid and idc:
            auth = TikTokLiveClient(unique_id)
            auth.web.set_session(sessionid, idc)
            attempts.append(auth)
        elif sessionid:
            log.warning("tiktok: sessionid set but tt-target-idc missing — "
                        "staying guest (CLIPSMITH_TIKTOK_IDC in .env)")

        for i, client in enumerate(attempts):
            connected = asyncio.Event()
            _attach(client)
            try:
                # A blocked handshake dies inside the client's own task instead of
                # raising here, so start() would hang forever and the watch would
                # silently count time — race the connect event against a deadline.
                task = asyncio.create_task(client.start(fetch_room_info=True))
                try:
                    await asyncio.wait_for(connected.wait(), timeout=45)
                except asyncio.TimeoutError:
                    task.cancel()
                    error = ("no chat connect within 45s — TikTok is likely "
                             "fingerprint-blocking this machine (DEVICE_BLOCKED); "
                             "wait for the block to lift or watch from another IP")
                    log.warning("tiktok chat: %s", error)
                    return
                await task          # connected: run until the room ends
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = str(exc)
                if i + 1 < len(attempts) and "age" in msg.lower():
                    log.info("tiktok: age-restricted room (%s) — retrying logged in",
                             msg[:90])
                    continue
                error = msg[:200]
                log.warning("tiktok chat: %s", error)
                return

    async def _tick():
        nonlocal last_report
        while True:
            await asyncio.sleep(report_every)
            now = time.time() - t0
            if should_stop and should_stop():
                raise _Stop
            if now - last_report >= report_every:
                last_report = now
                if on_progress:
                    try:
                        on_progress(now, total, spikes)
                    except Exception:
                        pass
                for w in detect_spikes(bins, top=top):
                    key = int(w["t0"])
                    if key in reported:
                        continue
                    if now - w["raw1"] < settle:
                        continue            # chat might still be going off — wait
                    reported.add(key)
                    spikes.append(w)
                    log.info("🔥 tiktok spike %s–%s  (peak %.0f heat, %d msgs, %d hype)",
                             fmt_clock(w["t0"]), fmt_clock(w["t1"]), w["peak"],
                             w["msgs"], w["hype"])
                    if on_spike:
                        on_spike(w)
            if now >= minutes * 60:
                raise _Stop

    async def _main():
        drive = asyncio.create_task(_drive())
        try:
            await asyncio.wait_for(_tick(), timeout=minutes * 60 + 30)
        except (asyncio.TimeoutError, _Stop):
            pass
        finally:
            drive.cancel()
            try:
                await drive
            except BaseException:
                pass

    try:
        asyncio.run(_main())
    except Exception as exc:               # never let a feed failure kill the watch
        error = error or str(exc)[:200]
        log.warning("tiktok chat watch stopped: %s", str(exc)[:200])

    result = {"channel": unique_id, "bin": BIN_S,
              "duration": round(time.time() - t0, 1), "total_msgs": total,
              "spikes": sorted(spikes, key=lambda w: w["t0"])}
    if error:
        result["error"] = error
    log.info("watched tiktok %s for %.0fs — %d messages, %d spike windows",
             unique_id, result["duration"], total, len(result["spikes"]))
    return result


def clip_window(spike: dict, pre: float = 15.0, post: float = 10.0) -> tuple[float, float]:
    """The clip window for a spike: `pre` seconds before chat started going off,
    `post` seconds after it calmed down (the reaction is the payoff, so the tail
    matters as much as the run-up). A spike may carry its own ``pre``/``post`` —
    audio spikes want the loud part near the head, not mid-clip."""
    raw0 = float(spike.get("raw0", spike.get("t0", 0.0)))
    raw1 = float(spike.get("raw1", spike.get("t1", 0.0)))
    return max(0.0, raw0 - float(spike.get("pre", pre))), raw1 + float(spike.get("post", post))


# --- loudness trigger: loud means clip ------------------------------------------------
# Chat reacts a beat AFTER the moment worth clipping; a scream, a slam or a music
# drop makes noise before anyone types. Measuring the recorded segments gives a
# second spike source that never waits for chat.
def _pull_url(info: dict) -> str:
    """The signed stream URL out of a TikTokLive room_info. FLV first: the CDN
    answers this machine's HLS pulls with 5XX while serving the FLV path fine —
    measured, not guessed. hls is the fallback where flv is absent."""
    su = info.get("stream_url")
    if not isinstance(su, dict):
        return ""
    flv = su.get("flv_pull_url")
    if isinstance(flv, dict):
        for v in flv.values():
            if isinstance(v, str) and v.startswith("http"):
                return v
    url = su.get("hls_pull_url")
    if isinstance(url, str) and url.startswith("http"):
        return url
    return ""


_ENERGY_MARGIN_DB = 7.0     # above this stream's own recent median…
_ENERGY_FLOOR_DB = -18.0    # …and loud enough in absolute terms
_ENERGY_SUPPRESS_S = 30.0   # one loud moment is one spike, not a burst
_ENERGY_BASELINE_N = 24     # segments of history the median is measured over


def watch_energy(rec, on_spike=None, should_stop=None, poll_s: float = 2.0) -> dict:
    """Measure each recorded segment's loudness and emit a spike when the stream
    itself gets loud against its own recent baseline. Returns {segments, spikes}."""
    import subprocess

    from collections import deque

    done = 0
    hist: deque[float] = deque(maxlen=_ENERGY_BASELINE_N)
    spikes: list[dict] = []
    last_fire = -1e9
    t0 = time.time()
    while not (should_stop and should_stop()):
        segs = sorted(rec.segdir.glob("s*.ts"))
        while done < len(segs):
            path = segs[done]
            done += 1
            try:
                r = subprocess.run(
                    ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                     "-af", "volumedetect", "-f", "null", "-"],
                    capture_output=True, text=True, timeout=60)
            except Exception as exc:
                log.warning("energy: %s unreadable (%s)", path.name, str(exc)[:80])
                continue
            mx = None
            for line in r.stderr.splitlines():
                if "max_volume:" in line:
                    mx = float(line.split("max_volume:")[-1].split(" dB")[0].strip())
            if mx is None:
                continue
            t_seg = (done - 1) * rec.seg_s
            hist.append(mx)
            base = statistics.median(hist) if len(hist) >= 6 else None
            if (base is not None and mx >= base + _ENERGY_MARGIN_DB
                    and mx >= _ENERGY_FLOOR_DB
                    and time.time() - t0 - last_fire >= _ENERGY_SUPPRESS_S):
                last_fire = time.time() - t0
                w = {"t0": round(t_seg, 1), "t1": round(t_seg + rec.seg_s, 1),
                     "raw0": round(t_seg, 1), "raw1": round(t_seg + rec.seg_s, 1),
                     "peak": round(mx, 1), "msgs": 0, "hype": 0, "src": "audio",
                     # the loud part is the hook: short lead-in, long payoff tail
                     "pre": 6.0, "post": 34.0}
                spikes.append(w)
                log.info("🔊 loud segment %s (%.0f dB vs median %.0f) — audio spike queued",
                         path.name, mx, base or 0.0)
                if on_spike:
                    on_spike(w)
        time.sleep(poll_s)
    return {"segments": done, "spikes": spikes}


def watch(channel: str, minutes: float = 60.0, out_path: str | Path | None = None,
          report_every: float = 5.0, top: int = 12, on_spike=None,
          on_progress=None, should_stop=None, settle: float = 6.0,
          state: dict | None = None) -> dict:
    """Watch chat for `minutes`, printing spikes as they happen. Returns (and
    optionally writes) {channel, bin, duration, spikes:[{t0,t1,peak,msgs,hype}]}.

    on_progress(elapsed, total_msgs, spikes) fires every report tick;
    should_stop() is polled each tick so a UI can end the watch early. A spike is
    only announced once chat has been quiet again for `settle` seconds, so what
    you get is a finished window, not one still climbing. `state` (optional) is
    filled with the live per-bin counters so a caller can rebuild the chat feed."""
    channel = channel.lstrip("#").lower().strip()
    if not channel:
        raise ValueError("empty channel name")
    sock = _connect(channel)
    t_start = time.time()
    bins: dict[int, list] = {}
    if state is not None:
        state.update({"bins": bins, "bin_s": BIN_S, "t_start": t_start})
    buf = b""
    reported: set[int] = set()
    spikes: list[dict] = []
    last_report = 0.0
    total = 0
    try:
        while time.time() - t_start < minutes * 60:
            sock.settimeout(max(1.0, report_every))
            timed_out = False
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                chunk, timed_out = b"", True
            if not chunk and not timed_out:      # connection closed by server
                log.warning("chat connection closed")
                break
            buf += chunk
            while b"\r\n" in buf:
                line, buf = buf.split(b"\r\n", 1)
                line = line.decode("utf-8", "replace").strip()
                if line.startswith("PING"):
                    sock.sendall(b"PONG :tmi.twitch.tv\r\n")
                    continue
                m = _PRIVMSG_RE.match(line)
                if not m:
                    continue
                t = time.time() - t_start
                b = int(t / BIN_S)
                cell = bins.setdefault(b, [0, 0, []])
                cell[0] += 1
                total += 1
                if _HYPE_RE.search(m.group(2)):
                    cell[1] += 1
                if len(cell[2]) < 6:
                    cm = _clean_msg(m.group(2))
                    if cm:
                        cell[2].append(cm)
            if time.time() - last_report >= report_every:
                last_report = time.time()
                if on_progress:
                    try:
                        on_progress(time.time() - t_start, total, spikes)
                    except Exception:
                        pass
                if should_stop and should_stop():
                    log.info("stop requested after %.0fs", time.time() - t_start)
                    break
                for w in detect_spikes(bins, top=top):
                    key = int(w["t0"])
                    if key in reported:
                        continue
                    if time.time() - t_start - w["raw1"] < settle:
                        continue        # chat might still be going off — wait it out
                    reported.add(key)
                    spikes.append(w)
                    log.info("🔥 spike %s–%s  (peak %.0f heat, %d msgs, %d hype)",
                             fmt_clock(w["t0"]), fmt_clock(w["t1"]), w["peak"],
                             w["msgs"], w["hype"])
                    if on_spike:
                        on_spike(w)
    except KeyboardInterrupt:
        log.info("stopped by user after %.0fs", time.time() - t_start)
    finally:
        try:
            sock.close()
        except OSError:
            pass

    result = {"channel": channel, "bin": BIN_S,
              "duration": round(time.time() - t_start, 1), "total_msgs": total,
              "spikes": sorted(spikes, key=lambda w: w["t0"])}
    log.info("watched #%s for %.0fs — %d messages, %d spike windows",
             channel, result["duration"], total, len(spikes))
    if out_path:
        save_json(Path(out_path), result)
        log.info("spikes written → %s", out_path)
    return result
