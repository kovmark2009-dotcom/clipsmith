"""Stage 2: word-level transcription with faster-whisper (CPU, int8)."""

from __future__ import annotations

import os

from .config import Config
from .util import Job, log, save_json

_MODEL_CACHE: dict[str, object] = {}


def get_whisper(cfg: Config):
    """Load (and cache) a faster-whisper model for this process."""
    key = cfg.whisper_model
    if key not in _MODEL_CACHE:
        from faster_whisper import WhisperModel

        threads = cfg.cpu_threads or (os.cpu_count() or 4)
        log.info("loading faster-whisper '%s' on CPU (int8, %d threads)…", key, threads)
        _MODEL_CACHE[key] = WhisperModel(key, device="cpu", compute_type="int8", cpu_threads=threads)
    return _MODEL_CACHE[key]


def transcribe(job: Job, cfg: Config) -> dict:
    """Transcribe job.audio -> job.transcript. Returns the transcript dict."""
    if job.transcript.exists():
        from .util import load_json

        log.info("reusing existing transcript.json")
        return load_json(job.transcript)

    model = get_whisper(cfg)
    job.emit("transcribe", 0.05, f"transcribing with whisper '{cfg.whisper_model}'")

    duration_box = {}

    def run(vad: bool):
        segments_iter, info = model.transcribe(
            str(job.audio),
            word_timestamps=True,
            vad_filter=vad,
            # a softer gate than the default 0.5: a voice over a music bed still
            # counts as speech here, sung lyrics over a beat still do not
            vad_parameters={"min_silence_duration_ms": 300, "threshold": 0.35},
            beam_size=5,
            condition_on_previous_text=False,
        )
        segs: list[dict] = []
        duration = max(float(info.duration or 0.0), 0.001)
        duration_box["d"] = duration

        def progress() -> None:
            last_end = segs[-1]["end"] if segs else 0.0
            job.emit("transcribe", 0.05 + 0.20 * min(1.0, last_end / duration),
                     f"transcribed {last_end / 60:.1f} / {duration / 60:.1f} min")

        for seg in segments_iter:
            words = []
            for w in seg.words or []:
                word = (w.word or "").strip()
                if not word:
                    continue
                words.append({
                    "start": round(float(w.start), 3),
                    "end": round(float(w.end), 3),
                    "word": word,
                    "prob": round(float(w.probability or 0.0), 3),
                })
            if not words:
                continue
            segs.append({
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "text": seg.text.strip(),
                "words": words,
            })
            progress()
        return segs, info

    gated, gated_info = run(True)
    segments, info = gated, gated_info
    if not segments:
        # The voice-activity gate can eat sung-over-a-music vocals whole — a rap or
        # pop clip then reads as "no speech" and the run dies on it. One retry with
        # the gate off beats a hard error; a genuinely silent file still produces
        # nothing and is rejected below on the word count.
        log.info("transcribe: the voice gate heard no speech — retrying without it")
        job.emit("transcribe", 0.05, "no speech with the voice gate — retrying without it")
        segments, info = run(False)

    duration = duration_box["d"]

    # Where the voice gate heard a voice — the caption layer only subtitles these
    # windows, so background music and sung lyrics never end up as captions. An
    # empty list means the whole clip is music and gets no captions at all.
    speech_segments = [{"start": s["start"], "end": s["end"]} for s in gated]

    transcript = {
        "speech_segments": speech_segments,
        "language": info.language,
        "language_probability": round(float(info.language_probability or 0.0), 3),
        "duration": round(duration, 3),
        "segments": segments,
    }
    save_json(job.transcript, transcript)
    n_words = sum(len(s["words"]) for s in segments)
    log.info("transcript: language=%s, %d segments, %d words", info.language, len(segments), n_words)
    if n_words == 0:
        raise RuntimeError("Transcript is empty — the video may have no speech. Cannot pick clips from it.")
    return transcript
