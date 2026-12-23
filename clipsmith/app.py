"""ClipSmith Gradio web UI: drop a video (or paste a URL), get ranked clip cards."""

from __future__ import annotations

import html
import threading
import time
from pathlib import Path

import gradio as gr

from .config import load_config
from .util import fmt_clock, load_json

_CSS = """
.cs-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px}
.cs-card{background:#1a1d23;border-radius:12px;overflow:hidden;border:1px solid #2a2e37;color:#e8eaed}
.cs-card video{width:100%;aspect-ratio:9/16;background:#000;display:block;object-fit:contain}
.cs-body{padding:12px}
.cs-score{display:inline-block;font-weight:700;padding:2px 10px;border-radius:99px;font-size:14px}
.cs-hi{background:#1d3b26;color:#7ee2a0}.cs-mid{background:#3b341d;color:#e2cf7e}.cs-lo{background:#3b1d1d;color:#e27e7e}
.cs-bd{color:#9aa0a6;font-size:12px;margin:6px 0}
.cs-card h3{font-size:14px;margin:6px 0 4px}
.cs-reason{font-size:12px;color:#c4c9cf;font-style:italic}
.cs-tags{margin-top:6px;font-size:12px;color:#7ea6e2}
"""


def _file_url(path: str) -> str:
    return "/gradio_api/file=" + Path(path).as_posix()


def _cards_html(result: dict) -> str:
    cards = []
    for i, c in enumerate(result["clips"], 1):
        cls = "cs-hi" if c["score"] >= 70 else "cs-mid" if c["score"] >= 50 else "cs-lo"
        b = c["breakdown"]
        tags = " ".join(f"#{t}" for t in c.get("hashtags", []))
        url = _file_url(c["file"])
        cards.append(f"""
<div class="cs-card">
  <video controls preload="metadata" src="{url}"></video>
  <div class="cs-body">
    <span class="cs-score {cls}">{c['score']}</span>
    <span class="cs-bd">H{b['hook']} F{b['flow']} V{b['value']} T{b['trend']} · {fmt_clock(c['start'])}–{fmt_clock(c['end'])}</span>
    <h3>{html.escape(c['title'])}</h3>
    <div class="cs-reason">{html.escape(c['reason'])}</div>
    <div class="cs-tags">{html.escape(tags)}</div>
    <a href="{url}" download style="color:#7ee2a0;font-size:12px">⬇ download</a>
  </div>
</div>""")
    head = (f"<style>{_CSS}</style><p style='color:#9aa0a6;font-size:13px'>"
            f"{len(result['clips'])} clips from a {fmt_clock(result['video_duration'])} video "
            f"in {result['elapsed_s']:.0f}s · model {html.escape(result['model'])}</p>")
    return head + f"<div class='cs-grid'>{''.join(cards)}</div>"


def _run(url_text: str, file: str | None, max_clips: float, whisper: str,
         model: str, emojis: bool, progress=gr.Progress()):
    src = (file or "").strip() or (url_text or "").strip()
    if not src:
        raise gr.Error("Provide a video file or paste a URL.")
    cfg = load_config(max_clips=int(max_clips), whisper_model=whisper,
                      model=model.strip() or None, emojis=bool(emojis))

    holder: dict = {}

    def target() -> None:
        try:
            from .pipeline import run_pipeline

            holder["result"] = run_pipeline(src, cfg, on_job=lambda j: holder.update(job=j))
        except Exception as exc:  # surfaced in the UI below
            holder["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    while thread.is_alive():
        time.sleep(1.0)
        job = holder.get("job")
        if job is not None and job.progress.exists():
            try:
                p = load_json(job.progress)
                progress(p["pct"], desc=f"{p['stage']}: {p['message']}")
            except Exception:
                pass
    thread.join()
    if "error" in holder:
        raise gr.Error(str(holder["error"]))
    job, _ = holder["result"]
    return _cards_html(load_json(job.clips))


def build() -> gr.Blocks:
    cfg = load_config()
    with gr.Blocks(title="ClipSmith", theme=gr.themes.Soft(primary_hue="green")) as demo:
        gr.Markdown("## 🎬 ClipSmith\nLong video in → ranked vertical clips out. "
                    "Runs entirely on this machine (LM Studio + faster-whisper).")
        with gr.Row():
            with gr.Column(scale=3):
                url_text = gr.Textbox(label="YouTube / podcast URL — or a local file path",
                                      placeholder="https://www.youtube.com/watch=…  or  C:\\videos\\podcast.mp4")
                file = gr.File(label="…or upload a video file", type="filepath")
            with gr.Column(scale=2):
                max_clips = gr.Slider(1, 10, value=cfg.max_clips, step=1, label="Max clips")
                whisper = gr.Dropdown(["tiny", "base", "small", "medium", "large-v3"],
                                      value=cfg.whisper_model, label="Whisper model (bigger = slower, smarter)")
                model_box = gr.Textbox(label="LM Studio model", value=cfg.model)
                emojis = gr.Checkbox(value=cfg.emojis, label="Caption emojis")
        run_btn = gr.Button("✂ Clip it", variant="primary")
        out = gr.HTML()
        run_btn.click(fn=_run, inputs=[url_text, file, max_clips, whisper, model_box, emojis],
                      outputs=out)
    return demo


def launch(port: int = 7860) -> None:
    import os

    os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")
    cfg = load_config()
    demo = build()
    demo.launch(server_name="127.0.0.1", server_port=port,
                allowed_paths=[str(cfg.work_dir)])
