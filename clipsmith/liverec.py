"""Record a live stream into rolling MPEG-TS segments so a hype spike can be cut
out the moment chat calms down, instead of waiting for the VOD to appear.

yt-dlp resolves the live HLS playlist (Twitch's official API does not hand out
playback URLs), then ffmpeg *copies* the muxed stream into ~10 s .ts segments — no
re-encode, so it costs almost no CPU and no quality. We keep a rolling buffer of
the last few minutes, which is all a spike cut ever needs.

Cutting a window is a byte-concat of the covering segments (MPEG-TS is
concatenatable by design) followed by one stream-copy trim, so it takes under a
second. Everything is addressed on one timeline: seconds since the recorder
joined the stream, which is the same clock the chat watcher runs on because both
start together.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .util import log, probe_video, run_ffmpeg

SEG_S = 10.0            # seconds per recorded segment
KEEP_S = 20 * 60.0      # keep this much of the buffer on disk
_MIN_KEEP = 6           # never prune fewer than this many segments


def stream_url(channel: str, sessionid: str = "", idc: str = "") -> str | None:
    """The live HLS playlist for a Twitch handle or a full stream URL — TikTok
    live included, yt-dlp's TikTokLiveIE resolves those — or None when the
    stream isn't up right now. Age-restricted TikTok rooms answer yt-dlp's
    guest lookup with "not live"; the sessionid cookie gets them the real
    answer."""
    import yt_dlp

    url = channel if channel.lower().startswith(("http://", "https://")) \
        else f"https://www.twitch.tv/{channel}"
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True,
            "skip_download": True, "format": "best"}
    if sessionid and "tiktok" in url.lower():
        cookies = f"sessionid={sessionid}; sessionid_ss={sessionid}; sid_tt={sessionid}"
        if idc:
            cookies += f"; tt-target-idc={idc}"
        opts["http_headers"] = {"Cookie": cookies}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info or not info.get("is_live"):
        return None
    return info.get("url") or info.get("manifest_url")


def _probe_ts(path: Path) -> tuple[float, float]:
    """(start_time, duration) of a segment, in the stream's own clock."""
    from .util import ffprobe_json

    fmt = ffprobe_json(path).get("format", {})
    return float(fmt.get("start_time") or 0.0), float(fmt.get("duration") or 0.0)


class Recorder:
    """Records one live channel into `out_dir/seg/s######.ts` on a continuous
    seconds-since-join timeline. `cut(a, b, out)` returns a playable mp4."""

    def __init__(self, channel: str, out_dir: str | Path, seg_s: float = SEG_S,
                 keep_s: float = KEEP_S, sessionid: str = "", idc: str = "") -> None:
        self.channel = channel
        self.sessionid = sessionid
        self.idc = idc
        self.dir = Path(out_dir)
        self.segdir = self.dir / "seg"
        self.segdir.mkdir(parents=True, exist_ok=True)
        self.seg_s = float(seg_s)
        self.keep_s = float(keep_s)
        # a playlist URL handed over by the chat client when yt-dlp's own live
        # check misreads the room — TikTok rotates signatures and the HTTP room
        # lookup can answer "not live" while the stream plainly is
        self._override_url: str | None = None
        self._override_fails = 0
        self.lock = threading.RLock()     # reentrant: helpers below call now()
        self.segs: list[dict] = []      # {path, start, end} on our timeline
        self.bytes = 0
        self.reconnects = 0
        self.error: str | None = None
        self.started = time.time()
        self._offset = 0.0              # pts -> our timeline, bumped on a pts reset
        self._idx = 0
        self._stop = threading.Event()
        self._proc = None
        self._thread: threading.Thread | None = None

    # ── lifecycle ────────────────────────────────────────────────────────────
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        if self._thread:
            self._thread.join(timeout=15)

    # ── the recording loop ───────────────────────────────────────────────────
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                with self.lock:
                    url = self._override_url
                if url is None:
                    url = stream_url(self.channel, self.sessionid, self.idc)
            except Exception as exc:
                self.error = f"could not resolve the live stream: {str(exc)[:140]}"
                log.warning("liverec: %s", self.error)
                self._stop.wait(10.0)
                continue
            if not url:
                self.error = "the channel is not live right now"
                log.warning("liverec: #%s is not live — retrying", self.channel)
                self._stop.wait(15.0)
                continue
            self.error = None
            got = self._record(url)
            if self._stop.is_set():
                break
            self.reconnects += 1
            if not got:
                log.warning("liverec: no video arrived from that playlist, retrying in 10 s")
                self._stop.wait(10.0)
                continue
            log.info("liverec: recording ended, reconnecting in 3 s")
            self._stop.wait(3.0)

    def _record(self, url: str) -> bool:
        """Record until the stream drops or we're stopped; True if video arrived."""
        import subprocess

        start_idx = self._idx
        # the segment muxer needs a %d pattern; -segment_start_number keeps the
        # numbering running on after a reconnect instead of overwriting
        pat = self.segdir / "s%06d.ts"
        args = ["-rw_timeout", "20000000", "-i", url, "-c", "copy",
                "-f", "segment", "-segment_time", f"{self.seg_s:.0f}",
                "-segment_start_number", str(self._idx),
                "-avoid_negative_ts", "make_zero", str(pat)]
        try:
            from .util import require_tool
            cmd = [require_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y"]
            if "tiktok" in self.channel.lower():
                # TikTok's CDN drops ffmpeg's default user agent mid-playlist;
                # the browser string is what the signed playlist expects
                cmd += ["-user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/126.0 Safari/537.36"]
            cmd += [*args]
        except Exception as exc:
            self.error = str(exc)[:160]
            log.error("liverec: %s", self.error)
            self._stop.wait(10.0)
            return False
        log.info("liverec: recording #%s → %s", self.channel, self.segdir)
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL)
        except OSError as exc:
            self.error = f"could not start ffmpeg: {exc}"
            log.error("liverec: %s", self.error)
            return False
        self._proc = proc
        while proc.poll() is None:
            self._collect()
            self.prune()
            time.sleep(0.5)
        self._proc = None
        code = proc.returncode
        self._collect()
        if code not in (0, 255) and not self._stop.is_set():
            log.warning("liverec: ffmpeg exited (%s)", code)
            if self._override_url:
                # a handed-over url that keeps dying is a dead signed link; after
                # three tries hand the resolution back to yt-dlp
                self._override_fails += 1
                if self._override_fails >= 3:
                    log.warning("liverec: handed-over url failed 3x — falling back to yt-dlp")
                    self._override_url = None
                    self._override_fails = 0
        else:
            self._override_fails = 0
        return self._idx > start_idx

    def _collect(self) -> None:
        """Index every finished segment. Segment N is finished once N+1 exists."""
        while True:
            f = self.segdir / f"s{self._idx:06d}.ts"
            nxt = self.segdir / f"s{self._idx + 1:06d}.ts"
            if not f.exists() or not nxt.exists():
                return
            try:
                st, dur = _probe_ts(f)
                if self.error and self.error.startswith("ffprobe could not"):
                    self.error = None          # probes read fine again — drop the old warning
            except Exception as exc:
                # a segment on disk nobody can measure is a dead buffer view with
                # nothing to show for it — say so instead of swallowing it in a
                # debug line (ffprobe missing is the usual reason)
                log.debug("liverec: unreadable segment %s (%s)", f.name, str(exc)[:80])
                self.error = self.error or (
                    f"ffprobe could not read the recorded segments — is ffprobe on PATH? "
                    f"({str(exc)[:100]})")
                dur = 0.0
                st = 0.0
            if dur <= 0.5:
                return
            with self.lock:
                prev_end = self.segs[-1]["end"] if self.segs else 0.0
                start = st + self._offset
                if start < prev_end - 1.0:      # pts reset (reconnect / ad midroll)
                    self._offset += prev_end - st
                    start = prev_end
                self.segs.append({"path": f, "start": start, "end": start + dur})
                self.bytes += f.stat().st_size
            self._idx += 1

    def prune(self) -> None:
        with self.lock:
            stale = [s for s in self.segs if s["end"] < self.now() - self.keep_s]
            stale = stale[:-_MIN_KEEP] if len(stale) > _MIN_KEEP else []
            for s in stale:
                self.segs.remove(s)
                try:
                    self.bytes -= s["path"].stat().st_size
                except OSError:
                    pass
        for s in stale:
            try:
                s["path"].unlink()
            except OSError:
                pass

    # ── reading the buffer ───────────────────────────────────────────────────
    def set_url(self, url: str) -> None:
        """Adopt a ready-made playlist URL (the chat client's room info). The
        override wins until a reconnect proves it dead, then yt-dlp gets another
        chance like before."""
        with self.lock:
            self._override_url = url or None
            self._override_fails = 0

    def now(self) -> float:
        with self.lock:
            return self.segs[-1]["end"] if self.segs else 0.0

    def ready(self) -> bool:
        return self.now() > 0.0

    def info(self) -> dict:
        with self.lock:
            n, mb = len(self.segs), round(self.bytes / 1e6, 1)
        return {"recorded": round(self.now(), 1), "segments": n, "mb": mb,
                "reconnects": self.reconnects, "error": self.error}

    def cut(self, a: float, b: float, out: str | Path) -> Path:
        """Copy [a, b] of the buffer out as a playable file."""
        a = max(0.0, float(a))
        b = float(b)
        with self.lock:
            cover = [s for s in self.segs if s["end"] > a and s["start"] < b]
        if not cover:
            raise RuntimeError(f"nothing recorded for {a:.0f}-{b:.0f}s "
                               f"(buffer holds {self.now():.0f}s)")
        if cover[0]["start"] > a + 1.0:
            log.warning("liverec: %.0f s of that window already rolled off the buffer",
                        cover[0]["start"] - a)
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".ts")
        with tmp.open("wb") as fh:
            for s in cover:
                with s["path"].open("rb") as src:
                    fh.write(src.read())
        a2 = max(0.0, a - cover[0]["start"])
        b2 = b - cover[0]["start"]
        try:
            run_ffmpeg(["-i", str(tmp), "-ss", f"{a2:.2f}", "-to", f"{b2:.2f}",
                        "-c", "copy", "-avoid_negative_ts", "make_zero", str(out)],
                       desc="cut live window")
        finally:
            tmp.unlink(missing_ok=True)
        try:
            got = probe_video(out)["duration"]
        except Exception as exc:
            raise RuntimeError(f"the cut window is not playable: {exc}") from None
        want = b - a
        if got < 0.5 * want:
            raise RuntimeError(f"cut came out {got:.0f}s of the {want:.0f}s asked for")
        if got < want - 1.0:
            log.info("liverec: window cut short (%.0fs of %.0fs — the stream edge)", got, want)
        return out
