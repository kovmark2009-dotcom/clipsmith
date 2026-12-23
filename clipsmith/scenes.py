"""Stage 4: shot-cut detection with PySceneDetect (used to snap clip edges)."""

from __future__ import annotations

from .util import Job, log, save_json


def detect_scenes(job: Job) -> list[float]:
    """Detect shot boundaries in job.source -> job.cuts.json (list of seconds)."""
    try:
        from scenedetect import detect, ContentDetector

        job.emit("scenes", 0.28, "detecting scene cuts")
        scene_list = detect(str(job.source), ContentDetector(threshold=27.0), show_progress=False)
        cuts = sorted({round(float(s.get_seconds()), 3) for _, s in scene_list if s is not None})
    except Exception as exc:  # scenedetect can choke on odd codecs; cuts are optional
        log.warning("scene detection failed (%s) — continuing without cuts", exc)
        cuts = []

    save_json(job.cuts, cuts)
    log.info("scene cuts: %d found", len(cuts))
    return cuts
