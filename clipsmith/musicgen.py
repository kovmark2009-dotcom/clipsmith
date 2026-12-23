"""#14 — synthesise a tiny royalty-free music + SFX pack locally (numpy only).

No downloads, no licensing risk: we generate one warm ambient/lo-fi loop plus a
whoosh and an impact, cache them under assets/music/, and render.py mixes them
under the clip audio. Drop your own loop.wav / whoosh.wav / impact.wav in that
folder to override the generated ones.
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SR = 48000
MUSIC_DIR = Path(__file__).resolve().parent / "assets" / "music"


def _write_wav(path: Path, x: np.ndarray) -> None:
    x = np.clip(np.asarray(x, dtype=np.float64), -1.0, 1.0)
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    pcm = (x * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def _lowpass(x: np.ndarray, taps: int = 64) -> np.ndarray:
    k = np.ones(taps) / taps
    return np.convolve(x, k, mode="same")


def _gen_loop(path: Path) -> None:
    dur, n = 8.0, int(SR * 8.0)
    t = np.arange(n) / SR
    rng = np.random.default_rng(7)

    pad = np.zeros(n)
    for f in (110.0, 164.81, 220.0, 261.63, 329.63, 392.0):   # A-minor add9 voicing
        detune = 1.0 + 0.0015 * np.sin(2 * np.pi * 0.1 * t)     # slow chorus
        pad += np.sin(2 * np.pi * f * t * detune)
    pad *= 0.7 + 0.3 * np.sin(2 * np.pi * 0.15 * t)             # gentle tremolo
    pad = _lowpass(pad, 96)
    pad /= (np.max(np.abs(pad)) + 1e-9)

    beat = np.zeros(n)
    period = 60.0 / 90.0                                        # 90 BPM
    for b in range(int(dur / period)):
        s = int(b * period * SR)
        L = int(0.2 * SR)
        if s + L > n:
            break
        tt = np.arange(L) / SR
        freq = 120 * np.exp(-tt * 30) + 45                      # pitch-dropping kick
        beat[s:s + L] += np.exp(-tt * 22) * np.sin(2 * np.pi * np.cumsum(freq) / SR)
        hs = s + int(period / 2 * SR)                            # offbeat hat
        HL = int(0.04 * SR)
        if hs + HL < n:
            hn = np.diff(rng.standard_normal(HL), prepend=0.0)
            beat[hs:hs + HL] += hn * np.exp(-np.arange(HL) / SR * 90) * 0.25
    beat /= (np.max(np.abs(beat)) + 1e-9)

    mix = np.tanh((pad * 0.62 + beat * 0.38) * 1.2)
    mix /= (np.max(np.abs(mix)) + 1e-9)
    mix *= 0.6
    f = int(0.03 * SR)                                           # seamless-ish loop seam
    mix[:f] *= np.linspace(0.0, 1.0, f)
    mix[-f:] *= np.linspace(1.0, 0.0, f)
    _write_wav(path, mix)


def _gen_whoosh(path: Path) -> None:
    n = int(SR * 0.7)
    rng = np.random.default_rng(11)
    noise = rng.standard_normal(n)
    dark = _lowpass(noise, 128)                                  # muffled start
    bright = noise - _lowpass(noise, 8)                          # airy end
    sweep = np.linspace(0.0, 1.0, n)
    w = dark * (1 - sweep) + bright * sweep                      # dark → bright rise
    w *= sweep ** 1.6 * (1.0 - np.linspace(0.0, 0.25, n))        # swell, short tail
    w /= (np.max(np.abs(w)) + 1e-9)
    pan = np.linspace(0.35, 0.65, n)                             # fly-by L → R
    st = np.stack([w * (1 - pan) * 1.3, w * pan * 1.3], axis=1)
    st /= (np.max(np.abs(st)) + 1e-9)
    _write_wav(path, st * 0.85)


def _gen_impact(path: Path) -> None:
    n = int(SR * 0.6)
    t = np.arange(n) / SR
    rng = np.random.default_rng(13)
    freq = 70 * np.exp(-t * 4) + 42                              # pitch-dropping sub
    sub = np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-t * 6)
    body = np.sin(2 * np.pi * 130 * t) * np.exp(-t * 16) * 0.6
    click = np.diff(rng.standard_normal(n), prepend=0.0) * np.exp(-t * 60) * 0.5
    imp = np.tanh((sub + body + click) * 1.6)                    # glue / punch
    imp /= (np.max(np.abs(imp)) + 1e-9)
    _write_wav(path, imp * 0.95)


def ensure_pack() -> dict[str, Path]:
    """Return {loop, whoosh, impact} wav paths, generating any that are missing."""
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    paths = {"loop": MUSIC_DIR / "loop.wav",
             "whoosh": MUSIC_DIR / "whoosh.wav",
             "impact": MUSIC_DIR / "impact.wav"}
    if not paths["loop"].exists():
        _gen_loop(paths["loop"])
    if not paths["whoosh"].exists():
        _gen_whoosh(paths["whoosh"])
    if not paths["impact"].exists():
        _gen_impact(paths["impact"])
    return paths
