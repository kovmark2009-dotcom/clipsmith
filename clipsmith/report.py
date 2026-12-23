"""Stage 11: human-facing output — rich terminal table + standalone HTML report."""

from __future__ import annotations

import html
from pathlib import Path

from .util import Job, fmt_clock


def render_report(result: dict):
    """A rich table of the finished clips for the terminal."""
    from rich.console import Console
    from rich.table import Table

    table = Table(title=f"ClipSmith — {len(result['clips'])} clips "
                        f"({fmt_clock(result['video_duration'])} source, {result['elapsed_s']:.0f}s elapsed)")
    off = result.get("trim_start") or 0.0
    table.add_column("#", justify="right")
    table.add_column("Score", justify="right")
    table.add_column("H/F/V/T", justify="center")
    table.add_column("Time")
    table.add_column("Title", max_width=44)
    table.add_column("Why")
    for i, c in enumerate(result["clips"], 1):
        b = c["breakdown"]
        score = str(c["score"])
        colored = ("[green]" if c["score"] >= 70 else "[yellow]" if c["score"] >= 50 else "[red]") + score
        table.add_row(
            str(i), colored, f"{b['hook']}/{b['flow']}/{b['value']}/{b['trend']}",
            f"{fmt_clock(c['start'] + off)}–{fmt_clock(c['end'] + off)}",
            c["title"], c["reason"][:60],
        )
    Console().print(table)


_CSS = """
body{font-family:system-ui,Arial,sans-serif;background:#101216;color:#e8eaed;margin:0;padding:24px}
h1{font-size:22px} .meta{color:#9aa0a6;font-size:13px;margin-bottom:24px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:20px}
.card{background:#1a1d23;border-radius:12px;overflow:hidden;border:1px solid #2a2e37}
.card video{width:100%;aspect-ratio:9/16;background:#000;display:block;object-fit:contain}
.body{padding:14px}
.score{display:inline-block;font-weight:700;padding:2px 10px;border-radius:99px;font-size:14px}
.s-hi{background:#1d3b26;color:#7ee2a0}.s-mid{background:#3b341d;color:#e2cf7e}.s-lo{background:#3b1d1d;color:#e27e7e}
.bd{color:#9aa0a6;font-size:12px;margin:6px 0}
h3{font-size:15px;margin:8px 0 4px}
.reason{font-size:13px;color:#c4c9cf;font-style:italic}
.tags{margin-top:8px;font-size:12px;color:#7ea6e2}
a.dl{display:inline-block;margin-top:10px;color:#7ee2a0;font-size:13px;text-decoration:none}
"""


def write_html_report(job: Job, result: dict) -> Path:
    out = job.dir / "report.html"
    off = result.get("trim_start") or 0.0
    cards = []
    for i, c in enumerate(result["clips"], 1):
        cls = "s-hi" if c["score"] >= 70 else "s-mid" if c["score"] >= 50 else "s-lo"
        b = c["breakdown"]
        tags = " ".join(f"#{t}" for t in c.get("hashtags", []))
        cards.append(f"""
<div class="card">
  <video controls preload="metadata" src="clips/{html.escape(Path(c['file']).name)}"></video>
  <div class="body">
    <span class="score {cls}">{c['score']}</span>
    <div class="bd">hook {b['hook']} · flow {b['flow']} · value {b['value']} · trend {b['trend']}
      · reframe {c['reframe']} · {fmt_clock(c['start'] + off)}–{fmt_clock(c['end'] + off)}</div>
    <h3>{html.escape(c['title'])}</h3>
    <div class="reason">{html.escape(c['reason'])}</div>
    <div class="bd">{html.escape(c.get('description', ''))}</div>
    <div class="tags">{html.escape(tags)}</div>
    <a class="dl" href="clips/{html.escape(Path(c['file']).name)}" download>⬇ download clip {i}</a>
  </div>
</div>""")
    out.write_text(f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ClipSmith — {html.escape(Path(result['source']).name if '://' not in result['source'] else 'web source')}</title>
<style>{_CSS}</style></head><body>
<h1>🎬 ClipSmith</h1>
<div class="meta">model {html.escape(result['model'])} · whisper {html.escape(result['whisper_model'])}
· language {html.escape(str(result['language']))} · {result['elapsed_s']:.0f}s elapsed</div>
<div class="grid">{''.join(cards)}</div>
</body></html>""", encoding="utf-8")
    return out
