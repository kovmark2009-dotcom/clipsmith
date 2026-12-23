"""ClipSmith command line interface."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .config import load_config
from .util import setup_logging

app = typer.Typer(
    name="clipsmith",
    help="Turn long videos into ranked, captioned, vertical viral-style clips — fully local.",
    add_completion=False,
)
yt_app = typer.Typer(help="Upload finished clips to your own YouTube channel (optional).")
app.add_typer(yt_app, name="youtube")
tt_app = typer.Typer(help="Post finished clips to your own TikTok (optional).")
app.add_typer(tt_app, name="tiktok")
ig_app = typer.Typer(help="Post finished clips to your own Instagram as Reels (optional).")
app.add_typer(ig_app, name="instagram")


def _echo(msg: str = "") -> None:
    """Print through the console's own codepage — campaign names carry odd glyphs
    and the Windows console (cp1252) would otherwise crash on them."""
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    typer.echo(str(msg).encode(enc, "replace").decode(enc, "replace"))


def _safe_streams() -> None:
    """Half of our log lines carry → or —, and stdout is cp1252 whenever it is
    redirected to a file, which would make logging itself raise. Replace instead."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:                           # a stream that can't be reconfigured
            pass


_safe_streams()


def _version_cb(value: bool) -> None:
    if value:
        typer.echo(f"clipsmith {__version__}")
        raise typer.Exit()


@app.command()
def run(
    src: str = typer.Argument(..., help="Path to a video file or a YouTube/podcast URL"),
    max_clips: Optional[int] = typer.Option(None, "-n", "--max-clips", help="How many clips to produce"),
    clip_min: Optional[float] = typer.Option(None, "--min", help="Minimum clip length (s)"),
    clip_max: Optional[float] = typer.Option(None, "--max", help="Maximum clip length (s)"),
    whisper: Optional[str] = typer.Option(None, "--whisper", help="Whisper size: tiny|base|small|medium|large-v3"),
    model: Optional[str] = typer.Option(None, "--model", help="LM Studio model id"),
    threshold: Optional[int] = typer.Option(None, "--threshold", help="Minimum virality score 0-99"),
    start_at: Optional[str] = typer.Option(None, "--from", help="Start clipping at this time (4800, 80:00 or 1:20:00)"),
    end_at: Optional[str] = typer.Option(None, "--to", help="Stop clipping at this time (same formats)"),
    style: Optional[str] = typer.Option(None, "--style", help="Moment detection: auto|gaming|talking"),
    spikes: Optional[str] = typer.Option(None, "--spikes",
                                         help="JSON of live spike windows (from 'clipsmith watch') — clip only those"),
    res: Optional[str] = typer.Option(None, "--res", help="Export resolution preset: 720|1080|1440"),
    no_editor: bool = typer.Option(False, "--no-editor", help="Skip the LLM editor re-cut pass"),
    no_emojis: bool = typer.Option(False, "--no-emojis", help="Disable caption emojis"),
    no_zoom: bool = typer.Option(False, "--no-zoom", help="Disable the auto push-in zoom"),
    no_music: bool = typer.Option(False, "--no-music", help="Disable background music + sound effects"),
    verbose: bool = typer.Option(False, "-v", "--verbose"),
) -> None:
    """Process one video end-to-end and write clips + report into work/<job>/."""
    setup_logging(verbose)
    from .util import load_json, parse_time
    try:
        trim_start = parse_time(start_at) if start_at else None
        trim_end = parse_time(end_at) if end_at else None
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2)
    cfg = load_config(
        max_clips=max_clips, clip_min=clip_min, clip_max=clip_max,
        whisper_model=whisper, model=model, score_threshold=threshold,
        trim_start=trim_start, trim_end=trim_end, style=style, resolution=res,
        editor=False if no_editor else None,
        emojis=False if no_emojis else None,
        auto_zoom=False if no_zoom else None,
        music=False if no_music else None, sfx=False if no_music else None,
    )
    if spikes:
        from . import live as live_mod
        data = load_json(Path(spikes))
        # take the same lead-in / tail around each spike that live auto-clip takes,
        # and keep each window whole (candidates.whole_clip) — the window is the clip
        cfg.spikes = [list(live_mod.clip_window(s, cfg.live_pre, cfg.live_post))
                      for s in data.get("spikes", [])]
        if not cfg.spikes:
            typer.echo(f"error: no spikes found in {spikes}", err=True)
            raise typer.Exit(2)
        typer.echo(f"clipping {len(cfg.spikes)} live spike window(s) from {spikes} "
                   f"({cfg.live_pre:g}s before → {cfg.live_post:g}s after each, kept whole)")
    from .pipeline import run_pipeline
    from .report import render_report
    from .util import load_json

    job, _ = run_pipeline(src, cfg)
    result = load_json(job.clips)
    render_report(result)
    typer.echo(f"\nClips:   {job.dir / 'clips'}")
    typer.echo(f"Report:  {job.dir / 'report.html'}")
    typer.echo(f"Data:    {job.clips}")


@app.command()
def watch(
    channel: str = typer.Argument(..., help="Twitch channel to watch (e.g. xQCSave, no #)"),
    minutes: float = typer.Option(60.0, "--minutes", "-m", help="How long to watch chat"),
    out: str = typer.Option("live_spikes.json", "--out", "-o", help="Where to write the spike windows"),
    verbose: bool = typer.Option(False, "-v", "--verbose"),
) -> None:
    """Watch a LIVE Twitch channel's chat and record its hype spikes for later clipping.

    Run this while the stream is live (ideally from its start), then afterwards:
      clipsmith run <VOD-url-or-file> --spikes live_spikes.json --style gaming
    """
    setup_logging(verbose)
    from .live import watch as _watch

    typer.echo(f"Watching #{channel.lstrip('#')} chat for {minutes:.0f} min — Ctrl+C to stop early.")
    res = _watch(channel, minutes=minutes, out_path=out)
    typer.echo(f"\n{len(res['spikes'])} spike windows → {out}")
    for s in res["spikes"]:
        typer.echo(f"  {s['t0']:>7.1f}s – {s['t1']:<7.1f}s  peak {s['peak']:.0f}  ({s['msgs']} msgs)")


@app.command()
def serve(
    port: int = typer.Option(8080, "--port", help="Local port for the web UI"),
    tailnet: bool = typer.Option(
        False, "--tailnet",
        help="Also serve Tailscale addresses, so a phone on your own tailnet can "
             "open it. Nothing else — not the Wi-Fi — gets through."),
    host: str = typer.Option(
        None, "--host", help="Interface to bind (default 127.0.0.1, this machine only)"),
    gradio: bool = typer.Option(False, "--gradio", help="Use the legacy Gradio UI instead"),
    no_browser: bool = typer.Option(False, "--no-browser", help="Don't open a browser automatically"),
    verbose: bool = typer.Option(False, "-v", "--verbose"),
) -> None:
    """Launch the ClipSmith web UI in your browser."""
    setup_logging(verbose)
    if gradio:
        from .app import launch

        launch(port=port)
    else:
        from .server import launch

        launch(port=port, open_browser=not no_browser, host=host, tailnet=tailnet)


@app.command()
def campaigns(
    board: str = typer.Option("gaming", "--board", "-b", help="gaming | streamers | overall"),
    brief: Optional[str] = typer.Option(None, "--brief",
                                        help="Read one campaign's rules: its row number on the board, or its URL"),
    refresh: bool = typer.Option(False, "--refresh", help="Ignore the hourly cache and re-fetch"),
) -> None:
    """List the best Content Rewards campaigns to clip for, and what they pay.

    Reads the free public board on rasaltechsolutions.com and each campaign's public
    brief on contentrewards.com — no account, no key, nothing is ever posted back.

      clipsmith campaigns                        # top gaming campaigns
      clipsmith campaigns --board streamers
      clipsmith campaigns --brief 3              # rules for row 3 of that board
    """
    from . import campaigns as camp

    cfg = load_config()
    try:
        if brief and not brief.startswith("http"):
            data = camp.board(board, cfg.work_dir, refresh)
            rows = data.get("rows", [])
            try:
                row = rows[int(brief) - 1]
            except (ValueError, IndexError):
                raise ValueError(f"no row {brief} on the {board} board")
            if not row.get("url"):
                raise ValueError(f"{row['name']} has no campaign link on the board")
            brief = row["url"]
        data = camp.brief(brief, cfg.work_dir, refresh) if brief \
            else camp.board(board, cfg.work_dir, refresh)
    except Exception as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)

    if brief:
        def usd(v, suffix=""):
            return f"${v:,.2f}{suffix}" if isinstance(v, (int, float)) else "—"
        _echo(data.get("title") or data.get("url"))
        for r in data.get("rates", []):
            _echo(f"  {r['platform']:<12} {usd(r.get('pays_per_1k'), '/1K')}"
                  f"   min {usd(r.get('min_payout'))}   max {usd(r.get('max_payout'))}")
        if data.get("budget_total"):
            _echo(f"  budget       ${data['budget_total']:,.0f}")
        if data.get("deadline"):
            _echo(f"  deadline     {data['deadline']}")
        if data.get("requirements"):
            _echo(f"\n{data['requirements']}\n")
        for rule in data.get("rules", []):
            _echo(f"  - {rule}")
        _echo(f"\n{data['url']}")
        return

    _echo(f"{data.get('intro') or (data['kind'] + ' board')}  "
          f"{('(updated ' + data['updated'] + ')') if data.get('updated') else ''}")
    _echo(f" {'#':<3}{'campaign':<38}{'$/1K':>7}{'left':>9}{'in':>5}{'per clipper':>13}")
    for row in data.get("rows", []):
        extra = (f"${row['per_clipper']:,.0f}" if row.get("per_clipper") is not None
                 else (f"score {row['score']}" if row.get("score") is not None else "—"))
        name = row["name"] if len(row["name"]) <= 37 else row["name"][:36] + "~"
        rate = f"{row['pays_per_1k']:.2f}" if row.get("pays_per_1k") is not None else "-"
        left = f"${row['budget_left']:,.0f}" if row.get("budget_left") is not None else "-"
        _echo(f" {row['rank']:<3}{name:<38}{rate:>7}{left:>9}{row['clippers']:>5}{extra:>13}")
    _echo(f"\nboard: {data['source']}   (rebuilt hourly — --refresh to re-read it now)")
    _echo("rules for one:  clipsmith campaigns --board "
          f"{data['kind']} --brief <row number>")


# ------------------------------------------------------------------ youtube

@yt_app.command("status")
def yt_status() -> None:
    """Is an OAuth client set up, and is a channel connected?"""
    from . import youtube

    cfg = load_config()
    st = youtube.connect_state(cfg, cfg.work_dir)
    _echo(f"OAuth client:  {'yes' if st['configured'] else 'no'}")
    _echo(f"connected:     {'yes' if st['connected'] else 'no'}")
    for c in st.get("channels") or []:
        _echo(f"               {'* ' if c['active'] else '  '}{c['title']}   {c['id']}")
    if st.get("channels"):
        _echo("               (* = uploads go here — switch with: clipsmith youtube use <id>)")
    if st.get("note"):
        _echo(f"note:          {st['note']}")
    if st["configured"] and not st["connected"]:
        _echo("next:          clipsmith youtube connect")


@yt_app.command("connect")
def yt_connect(
    redirect: str = typer.Option("http://127.0.0.1:8080/oauth/youtube", "--redirect",
                                 help="Must match an authorized redirect URI in Google Cloud"),
) -> None:
    """Connect a YouTube channel: open Google's consent page, paste back what it gives you.

    If `clipsmith serve` is running on that port, the browser lands on a "Connected"
    page and this command is not needed at all — the web UI does it for you.
    """
    from . import youtube

    cfg = load_config()
    try:
        _echo("\nOpen this in your browser and pick the channel to post to:\n")
        _echo(youtube.auth_url(cfg, redirect) + "\n")
        pasted = typer.prompt("Paste the code (or the whole redirect URL) Google sent you back")
        code = pasted.strip()
        if "code=" in code:
            import urllib.parse
            q = urllib.parse.parse_qs(urllib.parse.urlparse(code).query)
            code = (q.get("code") or [""])[0]
        youtube.exchange(code, cfg, redirect, cfg.work_dir)
        chans = youtube.channels(cfg, cfg.work_dir)
        _echo(f"\nConnected. Channel(s): {', '.join(c['title'] for c in chans) or '—'}")
        _echo(f"Tokens kept in {cfg.work_dir / 'youtube.json'}")
    except youtube.YouTubeError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)


@yt_app.command("channels")
def yt_channels() -> None:
    """List every channel ClipSmith is connected to (one connect = one channel)."""
    from . import youtube

    cfg = load_config()
    chans = youtube.connect_state(cfg, cfg.work_dir).get("channels") or []
    if not chans:
        _echo("nothing connected yet — run: clipsmith youtube connect")
        raise typer.Exit(1)
    for c in chans:
        _echo(f"{'* ' if c['active'] else '  '}{c['title']}   {c['id']}")


@yt_app.command("use")
def yt_use(
    channel_id: str = typer.Argument(..., help="Channel id from `clipsmith youtube channels`"),
) -> None:
    """Make one of the connected channels the one uploads go to."""
    from . import youtube

    cfg = load_config()
    try:
        youtube.set_active(cfg.work_dir, channel_id)
    except youtube.YouTubeError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)
    _echo(f"uploads now go to {channel_id}")


@yt_app.command("forget")
def yt_forget(
    channel_id: str = typer.Argument(..., help="Channel id to disconnect"),
) -> None:
    """Disconnect one channel. Its token is deleted; the others stay connected."""
    from . import youtube

    cfg = load_config()
    try:
        youtube.forget(cfg.work_dir, channel_id)
    except youtube.YouTubeError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)
    _echo(f"disconnected {channel_id}")


@yt_app.command("upload")
def yt_upload(
    file: Path = typer.Argument(..., exists=True, help="The mp4 to upload"),
    title: Optional[str] = typer.Option(None, "--title", "-t", help="Video title (max 100 chars)"),
    desc: str = typer.Option("", "--desc", "-d", help="Description"),
    tags: str = typer.Option("", "--tags", help="Comma-separated tags"),
    privacy: Optional[str] = typer.Option(None, "--privacy",
                                          help="public | unlisted | private (default: CLIPSMITH_YT_PRIVACY)"),
    channel: Optional[str] = typer.Option(None, "--channel",
                                          help="Channel id to post to (default: the active one)"),
) -> None:
    """Upload one finished clip to a connected YouTube channel."""
    from . import youtube

    cfg = load_config()
    try:
        out = youtube.upload(file, title or file.stem, desc,
                             [t.strip() for t in tags.split(",") if t.strip()],
                             cfg=cfg, work_dir=cfg.work_dir,
                             privacy=privacy or cfg.yt_privacy, category=cfg.yt_category,
                             channel_id=channel)
    except youtube.YouTubeError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)
    _echo(f"uploaded: {out['title']}\n         {out['url']}  ({out['privacy']})")


# ------------------------------------------------------- tiktok / instagram

def _paste_code(prompt: str) -> str:
    """The platforms send the code back on a redirect URL; accept either form."""
    pasted = typer.prompt(prompt).strip()
    if "code=" in pasted:
        import urllib.parse
        q = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).query)
        pasted = (q.get("code") or [""])[0]
    return pasted


@tt_app.command("status")
def tt_status() -> None:
    """Is an OAuth app set up, and is a TikTok account connected?"""
    from . import tiktok

    cfg = load_config()
    st = tiktok.connect_state(cfg, cfg.work_dir)
    _echo(f"OAuth app:     {'yes' if st['configured'] else 'no'}")
    _echo(f"connected:     {'yes' if st['connected'] else 'no'}")
    _echo(f"mode:          {cfg.tt_mode}   privacy asked for: {cfg.tt_privacy}")
    if st.get("note"):
        _echo(f"note:          {st['note']}")
    if st["configured"] and not st["connected"]:
        _echo("next:          clipsmith tiktok connect")


@tt_app.command("connect")
def tt_connect(
    redirect: str = typer.Option("http://127.0.0.1:8080/oauth/tiktok", "--redirect",
                                 help="Must match a redirect URI on the TikTok app "
                                      "(localhost + a port only)"),
) -> None:
    """Connect TikTok: open the consent page, paste back what it gives you."""
    from . import tiktok

    cfg = load_config()
    try:
        _echo("\nOpen this in your browser and authorize the clip posting scopes:\n")
        _echo(tiktok.auth_url(cfg, redirect) + "\n")
        code = _paste_code("Paste the code (or the whole redirect URL) TikTok sent back")
        tiktok.exchange(code, cfg, redirect, cfg.work_dir)
        _echo(f"\nConnected. Tokens kept in {cfg.work_dir / 'tiktok.json'}")
        _echo("Unaudited apps can only post PRIVATE (SELF_ONLY) — that is TikTok's rule.")
    except tiktok.TikTokError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)


@tt_app.command("options")
def tt_options() -> None:
    """Ask TikTok what this account is actually allowed to post."""
    from . import tiktok

    cfg = load_config()
    try:
        info = tiktok.creator_info(cfg, cfg.work_dir)
    except tiktok.TikTokError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)
    for row in info.get("list") or []:
        _echo(f"{row.get('privacy_level'):<22} {row.get('title') or ''}")
    if info.get("max_video_post_duration_sec"):
        _echo(f"max length:    {info['max_video_post_duration_sec']} s")


@tt_app.command("post")
def tt_post(
    file: Path = typer.Argument(..., exists=True, help="The mp4 to post"),
    caption: str = typer.Option("", "--caption", "-c", help="Caption (max 2200 chars)"),
    privacy: Optional[str] = typer.Option(None, "--privacy",
                                          help="SELF_ONLY | PUBLIC_TO_EVERYONE | ... "
                                               "(default: CLIPSMITH_TT_PRIVACY)"),
    draft: bool = typer.Option(False, "--draft",
                               help="Drop it in the TikTok app's inbox instead of posting"),
) -> None:
    """Post one finished clip to the connected TikTok."""
    from . import tiktok

    cfg = load_config()
    try:
        out = tiktok.post(file, caption or file.stem, cfg=cfg, work_dir=cfg.work_dir,
                          privacy=privacy, mode="draft" if draft else None)
    except tiktok.TikTokError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)
    _echo(f"status:  {out.get('status')}")
    _echo(f"privacy: {out.get('privacy')}")
    if out.get("url"):
        _echo(f"url:     {out['url']}")
    if out.get("note"):
        _echo(f"note:    {out['note']}")
    if out.get("fail_reason"):
        _echo(f"failed:  {out['fail_reason']}")


@ig_app.command("status")
def ig_status() -> None:
    """Is an OAuth app set up, and is an Instagram account connected?"""
    from . import instagram

    cfg = load_config()
    st = instagram.connect_state(cfg, cfg.work_dir)
    _echo(f"OAuth app:     {'yes' if st['configured'] else 'no'}")
    _echo(f"connected:     {'yes' if st['connected'] else 'no'}")
    if st.get("username"):
        _echo(f"account:       @{st['username']}  ({st.get('account_type') or 'type unknown'})")
    _echo(f"upload path:   {cfg.ig_upload}"
          + (f"   public base: {cfg.ig_public_base}" if cfg.ig_public_base else ""))
    if st.get("note"):
        _echo(f"note:          {st['note']}")
    if st["configured"] and not st["connected"]:
        _echo("next:          clipsmith instagram connect")


@ig_app.command("connect")
def ig_connect(
    redirect: str = typer.Option("http://127.0.0.1:8080/oauth/instagram", "--redirect",
                                 help="Must match a Valid OAuth Redirect URI on the app"),
) -> None:
    """Connect Instagram: open the consent page, paste back what it gives you."""
    from . import instagram

    cfg = load_config()
    try:
        _echo("\nOpen this in your browser and log in with the account to post to:\n")
        _echo(instagram.auth_url(cfg, redirect) + "\n")
        code = _paste_code("Paste the code (or the whole redirect URL) Instagram sent back")
        tok = instagram.exchange(code, cfg, redirect, cfg.work_dir)
        _echo(f"\nConnected as @{tok.get('username') or tok.get('ig_user_id')} "
              f"({tok.get('account_type') or 'type unknown'})")
        _echo(f"Tokens kept in {cfg.work_dir / 'instagram.json'} (good for 60 days)")
    except instagram.InstagramError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)


@ig_app.command("post")
def ig_post(
    file: Path = typer.Argument(..., exists=True, help="The mp4 to publish as a Reel"),
    caption: str = typer.Option("", "--caption", "-c", help="Caption (max 2200 chars, "
                                                            "max 30 hashtags)"),
) -> None:
    """Publish one finished clip as a Reel on the connected Instagram."""
    from . import instagram

    cfg = load_config()
    try:
        out = instagram.post(file, caption or file.stem, cfg=cfg, work_dir=cfg.work_dir)
    except instagram.InstagramError as exc:
        _echo(f"error: {exc}")
        raise typer.Exit(1)
    _echo(f"published: {out.get('permalink') or out.get('id')}")
    if out.get("note"):
        _echo(f"note:      {out['note']}")


if __name__ == "__main__":
    app()
