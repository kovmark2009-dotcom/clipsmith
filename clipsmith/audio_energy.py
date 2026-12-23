"""Stage 3: cheap audio "arousal" signal — RMS energy in fixed hops, numpy only."""

from __future__ import annotations

import wave

import numpy as np

from .util import Job, log, save_json

HOP = 0.5  # seconds per energy window


def compute_energy(job: Job) -> dict:
    """Read job.audio (16 kHz mono s16le) -> job.energy.json with normalized RMS."""
    with wave.open(str(job.audio), "rb") as wf:
        sr = wf.getframerate()
        n = wf.getnframes()
        raw = wf.readframes(n)
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    hop_samples = int(HOP * sr)
    n_windows = max(1, len(samples) // hop_samples)
    trimmed = samples[: n_windows * hop_samples].reshape(n_windows, hop_samples)
    rms = np.sqrt(np.mean(trimmed**2, axis=1) + 1e-12)

    # normalize to 0..1 with a soft floor so silence stays near 0
    peak = float(np.percentile(rms, 98)) or 1.0
    norm = np.clip(rms / peak, 0.0, 1.0)

    # excitement relative to the stream's OWN baseline: z-score against a sliding
    # ±30 s window. A scream in a quiet game and a hype call in a loud game both
    # pop, instead of only the loud game ever scoring.
    k = min(int(60.0 / HOP) | 1, len(norm) | 1)  # short clips: window can't exceed the clip
    k = max(k, 3)
    box = np.ones(k) / k
    mean_f = np.convolve(norm, box, mode="same")
    var_f = np.convolve(norm**2, box, mode="same") - mean_f**2
    mean, var = mean_f[: len(norm)], var_f[: len(norm)]
    z = (norm - mean) / np.sqrt(np.maximum(var, 1e-6))

    energy = {"hop": HOP, "rms": [round(float(v), 4) for v in norm],
              "z": [round(float(np.clip(v, -3, 8)), 3) for v in z]}
    save_json(job.energy, energy)
    log.info("audio energy: %d windows of %.1fs", n_windows, HOP)
    job.emit("energy", 0.27, f"audio energy computed over {n_windows * HOP / 60:.1f} min")
    return energy
