"""Configuration for ClipSmith, loaded from environment / .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Load .env before the dataclass exists: field defaults run at instantiation,
# i.e. before __post_init__, so anything read through _env in a default would
# otherwise never see a .env value at all.
load_dotenv(PROJECT_ROOT / ".env")

# 9:16 export presets — CLIPSMITH_RES picks one; ASS PlayRes stays 1080x1920 and
# libass scales the whole overlay layer to whatever output size is chosen.
RES_PRESETS = {"720": (720, 1280), "1080": (1080, 1920), "1440": (1440, 2560)}


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    # --- LLM (LM Studio, OpenAI-compatible) ---
    base_url: str = field(default_factory=lambda: _env("LMSTUDIO_BASE_URL", "http://localhost:1234/v1"))
    model: str = field(default_factory=lambda: _env("CLIPSMITH_MODEL", "qwen/qwen3.8-27b"))
    llm_timeout: float = field(default_factory=lambda: _env_float("CLIPSMITH_LLM_TIMEOUT", 600.0))

    # --- transcription ---
    whisper_model: str = field(default_factory=lambda: _env("CLIPSMITH_WHISPER_MODEL", "small"))
    cpu_threads: int = field(default_factory=lambda: _env_int("CLIPSMITH_CPU_THREADS", 0))  # 0 = auto

    # --- clip selection ---
    trim_start: float = 0.0          # seconds; ignore everything before this in the source
    trim_end: float | None = None    # seconds; None = to the end of the source
    style: str = "auto"              # "auto" | "gaming" | "talking" — moment-detection tuning
    max_clips: int = field(default_factory=lambda: _env_int("CLIPSMITH_MAX_CLIPS", 5))
    clip_min: float = field(default_factory=lambda: _env_float("CLIPSMITH_CLIP_MIN", 20.0))
    clip_max: float = field(default_factory=lambda: _env_float("CLIPSMITH_CLIP_MAX", 75.0))
    score_threshold: int = field(default_factory=lambda: _env_int("CLIPSMITH_SCORE_THRESHOLD", 0))
    max_candidates: int = field(default_factory=lambda: _env_int("CLIPSMITH_MAX_CANDIDATES", 40))
    candidates_per_call: int = field(default_factory=lambda: _env_int("CLIPSMITH_CANDIDATES_PER_CALL", 8))
    editor: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_EDITOR", True))  # global re-cut pass
    editor_candidates: int = field(default_factory=lambda: _env_int("CLIPSMITH_EDITOR_CANDIDATES", 12))

    # --- rendering ---
    reframe_mode: str = "face"            # "face" | "region" | "split"
    region: list[float] | None = None     # [x, y, w, h] as 0..1 fractions of the source frame
    region2: list[float] | None = None    # split mode: second box (gameplay); `region` is the facecam
    auto_facecam: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_AUTOFACECAM", True))
    # gaming + face mode: auto-detect the facecam PIP and switch to the split layout
    emojis: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_EMOJIS", True))
    resolution: str = field(default_factory=lambda: _env("CLIPSMITH_RES", "1080"))
    out_width: int = 1080
    out_height: int = 1920
    crf: int = field(default_factory=lambda: _env_int("CLIPSMITH_CRF", 18))
    fps: float = field(default_factory=lambda: _env_float("CLIPSMITH_FPS", 30.0))

    # --- engagement layer (#4/#5/#14) ---
    auto_zoom: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_AUTOZOOM", True))
    # slow cinematic push-in on the subject during the clip (Ken-Burns punch-in)
    progress_bar: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_PROGRESS", True))
    cta_text: str = field(default_factory=lambda: _env("CLIPSMITH_CTA", "FOLLOW for part 2"))
    # outro call-to-action shown in the last seconds ("" disables it)
    music: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_MUSIC", True))
    sfx: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_SFX", True))
    hook_override: str = ""              # exact banner burned in, for one run; "" = the model's
    caption_ranges: list | None = None   # [start,end] windows to subtitle; [] = none; None = all words
    prelude: list | None = None          # [start,end] windows spliced ahead of the source as a cold open
    hook_scale_pct: int = field(default_factory=lambda: _env_int("CLIPSMITH_HOOK_SCALE_PCT", 100))
    hook_margin_v: int = field(default_factory=lambda: _env_int("CLIPSMITH_HOOK_MARGIN_V", 0))
    hook_show_s: float = 0.0              # banner leaves after this many seconds (0 = whole clip)
    # auto background-music bed + whoosh/impact sound effects (locally synthesised)
    hook_plate: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_HOOK_PLATE", False))
    # put a translucent dark plate behind the hook banner (off = the plain
    # white-text-with-black-outline look the big clipping channels use)
    hook_glow: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_HOOK_GLOW", True))
    # faint accent-coloured halo under the banner — the colour the loud clip
    # styles carry. Off leaves the plain outlined banner.

    # --- campaign watermark ---
    # A picture the campaign brief links to, burned in over every clip ("" = off).
    # Fetched and validated by watermark.fetch() before the run starts.
    wm_path: str = ""
    wm_pos: str = "bottom_right"   # top_left|top_center|top_right|center|bottom_*
    wm_scale: float = 0.12         # watermark width as a fraction of the clip width
    wm_opacity: float = 0.85       # alpha of the burned-in image, 0..1

    # --- live mode ---
    spikes: list | None = None       # [[t0, t1], …] source-absolute windows to clip, from live.py
    live_pre: float = field(default_factory=lambda: _env_float("CLIPSMITH_LIVE_PRE", 15.0))
    # seconds of lead-in taken before a chat spike starts
    live_post: float = field(default_factory=lambda: _env_float("CLIPSMITH_LIVE_POST", 10.0))
    # a spike window is grown to at least this long — short chat runs alone make
    # clips that end before the payoff lands
    live_clip_min_s: float = field(default_factory=lambda: _env_float("CLIPSMITH_LIVE_CLIP_MIN", 20.0))
    # seconds of tail taken after chat calms down (the reaction is the payoff)
    live_buffer: float = field(default_factory=lambda: _env_float("CLIPSMITH_LIVE_BUFFER", 20.0))
    # loudness trigger: recorded segments that get loud against their own baseline
    # spike on their own, without waiting for chat to notice
    live_energy: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_LIVE_ENERGY", True))
    # LLM tightening: the local model re-trims each spike window to the moment
    # inside it instead of shipping the whole grown window
    live_tighten: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_LIVE_TIGHTEN", True))
    # your TikTok sessionid cookie — only needed for age-restricted live rooms,
    # which refuse guest connections; leave empty unless a stream demands it
    tiktok_sessionid: str = field(default_factory=lambda: _env("CLIPSMITH_TIKTOK_SESSIONID", ""))
    # the tt-target-idc cookie (same cookie list as sessionid): TikTokLive refuses
    # a sessionid without it; guest mode is used when either is missing
    tiktok_idc: str = field(default_factory=lambda: _env("CLIPSMITH_TIKTOK_IDC", ""))
    # minutes of live video kept on disk while auto-clipping
    whole_clip: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_WHOLE_CLIP", True))
    # spike windows are kept whole: when `spikes` says what to keep, that window IS
    # the clip (no speech-boundary re-cut, no LLM picking a shorter slice out of it)

    # --- youtube uploads (optional) ---
    yt_client_id: str = field(default_factory=lambda: _env("CLIPSMITH_YT_CLIENT_ID", ""))
    yt_client_secret: str = field(default_factory=lambda: _env("CLIPSMITH_YT_CLIENT_SECRET", ""))
    yt_privacy: str = field(default_factory=lambda: _env("CLIPSMITH_YT_PRIVACY", "public"))
    # 20 = Gaming, 24 = Entertainment (YouTube video categories)
    yt_category: str = field(default_factory=lambda: _env("CLIPSMITH_YT_CATEGORY", "20"))

    # --- TikTok posting (optional) ---
    tt_client_key: str = field(default_factory=lambda: _env("CLIPSMITH_TT_CLIENT_KEY", ""))
    tt_client_secret: str = field(default_factory=lambda: _env("CLIPSMITH_TT_CLIENT_SECRET", ""))
    # what to ask TikTok for; an unaudited app is forced down to SELF_ONLY by the API
    tt_privacy: str = field(default_factory=lambda: _env("CLIPSMITH_TT_PRIVACY", "SELF_ONLY"))
    # "direct" publishes, "draft" drops the clip in the TikTok app's inbox instead.
    # Draft is the default because an unaudited app can only publish privately, and a
    # private clip pays nothing — in the inbox you tap Post yourself and pick "Everyone".
    tt_mode: str = field(default_factory=lambda: _env("CLIPSMITH_TT_MODE", "draft"))
    # what to ask consent for. TikTok refuses the whole authorise call with a "scope"
    # error if any word here is not enabled on the app (the sandbox and production
    # environments each keep their own list), so this is settable rather than fixed.
    tt_scopes: str = field(default_factory=lambda: _env(
        "CLIPSMITH_TT_SCOPES", "video.publish,video.upload"))

    # --- Instagram posting (optional) ---
    ig_client_id: str = field(default_factory=lambda: _env("CLIPSMITH_IG_CLIENT_ID", ""))
    ig_client_secret: str = field(default_factory=lambda: _env("CLIPSMITH_IG_CLIENT_SECRET", ""))
    ig_user_id: str = field(default_factory=lambda: _env("CLIPSMITH_IG_USER_ID", ""))
    # "auto" tries the direct (resumable) upload then the public-URL one; or force one
    ig_upload: str = field(default_factory=lambda: _env("CLIPSMITH_IG_UPLOAD", "auto"))
    # public URL prefix your work/ clips are reachable on, for the video_url path
    ig_public_base: str = field(default_factory=lambda: _env("CLIPSMITH_IG_PUBLIC_BASE", ""))
    ig_share_feed: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_IG_SHARE_FEED", True))
    # also show the Reel in the Feed tab
    ig_ai_label: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_IG_AI_LABEL", False))
    # ask Instagram to label the clip as AI-generated

    # --- web UI reach ---
    # 127.0.0.1 keeps the app to this machine. "0.0.0.0" lets other devices in —
    # with tailnet_only on, only Tailscale addresses and this machine itself are
    # then served, so the Wi-Fi stays shut even though the port is open.
    serve_host: str = field(default_factory=lambda: _env("CLIPSMITH_HOST", "127.0.0.1"))
    tailnet_only: bool = field(default_factory=lambda: _env_bool("CLIPSMITH_TAILNET", False))

    # --- paths ---
    work_dir: Path = field(default_factory=lambda: Path(_env("CLIPSMITH_WORK_DIR", str(PROJECT_ROOT / "work"))))
    models_dir: Path = field(default_factory=lambda: Path(_env("CLIPSMITH_MODELS_DIR", str(PROJECT_ROOT / "models"))))

    def __post_init__(self) -> None:
        load_dotenv(PROJECT_ROOT / ".env")
        # re-read after dotenv
        self.base_url = _env("LMSTUDIO_BASE_URL", self.base_url)
        self.model = _env("CLIPSMITH_MODEL", self.model)
        self.whisper_model = _env("CLIPSMITH_WHISPER_MODEL", self.whisper_model)
        self.max_clips = _env_int("CLIPSMITH_MAX_CLIPS", self.max_clips)
        self.clip_min = _env_float("CLIPSMITH_CLIP_MIN", self.clip_min)
        self.clip_max = _env_float("CLIPSMITH_CLIP_MAX", self.clip_max)
        self.score_threshold = _env_int("CLIPSMITH_SCORE_THRESHOLD", self.score_threshold)
        self.max_candidates = _env_int("CLIPSMITH_MAX_CANDIDATES", self.max_candidates)
        self.editor = _env_bool("CLIPSMITH_EDITOR", self.editor)
        self.whole_clip = _env_bool("CLIPSMITH_WHOLE_CLIP", self.whole_clip)
        self.editor_candidates = _env_int("CLIPSMITH_EDITOR_CANDIDATES", self.editor_candidates)
        self.emojis = _env_bool("CLIPSMITH_EMOJIS", self.emojis)
        self.cpu_threads = _env_int("CLIPSMITH_CPU_THREADS", self.cpu_threads)
        self.auto_zoom = _env_bool("CLIPSMITH_AUTOZOOM", self.auto_zoom)
        self.progress_bar = _env_bool("CLIPSMITH_PROGRESS", self.progress_bar)
        self.cta_text = _env("CLIPSMITH_CTA", self.cta_text)
        self.music = _env_bool("CLIPSMITH_MUSIC", self.music)
        self.sfx = _env_bool("CLIPSMITH_SFX", self.sfx)
        self.hook_plate = _env_bool("CLIPSMITH_HOOK_PLATE", self.hook_plate)
        self.hook_glow = _env_bool("CLIPSMITH_HOOK_GLOW", self.hook_glow)
        self.work_dir = Path(_env("CLIPSMITH_WORK_DIR", str(self.work_dir)))
        self.yt_client_id = _env("CLIPSMITH_YT_CLIENT_ID", self.yt_client_id)
        self.yt_client_secret = _env("CLIPSMITH_YT_CLIENT_SECRET", self.yt_client_secret)
        self.yt_privacy = _env("CLIPSMITH_YT_PRIVACY", self.yt_privacy)
        self.yt_category = _env("CLIPSMITH_YT_CATEGORY", self.yt_category)
        self.tt_client_key = _env("CLIPSMITH_TT_CLIENT_KEY", self.tt_client_key)
        self.tt_client_secret = _env("CLIPSMITH_TT_CLIENT_SECRET", self.tt_client_secret)
        self.tt_privacy = _env("CLIPSMITH_TT_PRIVACY", self.tt_privacy)
        self.tt_mode = _env("CLIPSMITH_TT_MODE", self.tt_mode)
        self.tt_scopes = _env("CLIPSMITH_TT_SCOPES", self.tt_scopes)
        self.ig_client_id = _env("CLIPSMITH_IG_CLIENT_ID", self.ig_client_id)
        self.ig_client_secret = _env("CLIPSMITH_IG_CLIENT_SECRET", self.ig_client_secret)
        self.ig_user_id = _env("CLIPSMITH_IG_USER_ID", self.ig_user_id)
        self.ig_upload = _env("CLIPSMITH_IG_UPLOAD", self.ig_upload)
        self.ig_public_base = _env("CLIPSMITH_IG_PUBLIC_BASE", self.ig_public_base)
        self.ig_share_feed = _env_bool("CLIPSMITH_IG_SHARE_FEED", self.ig_share_feed)
        self.ig_ai_label = _env_bool("CLIPSMITH_IG_AI_LABEL", self.ig_ai_label)
        self.models_dir = Path(_env("CLIPSMITH_MODELS_DIR", str(self.models_dir)))
        self.serve_host = _env("CLIPSMITH_HOST", self.serve_host).strip()
        self.tailnet_only = _env_bool("CLIPSMITH_TAILNET", self.tailnet_only)
        # resolution preset drives the output size (an explicit out_width override
        # passed to load_config still wins — it's applied after __post_init__)
        self.resolution = _env("CLIPSMITH_RES", self.resolution).strip().lower()
        if self.resolution not in RES_PRESETS:
            self.resolution = "1080"
        self.out_width, self.out_height = RES_PRESETS[self.resolution]


def load_config(**overrides) -> Config:
    """Build a Config, letting explicit keyword overrides win over env."""
    cfg = Config()
    for key, value in overrides.items():
        if value is not None:
            if not hasattr(cfg, key):
                raise KeyError(f"Unknown config option: {key}")
            setattr(cfg, key, value)
    # a resolution override re-applies the preset (an explicit out_width still wins)
    res = overrides.get("resolution")
    if res and "out_width" not in overrides:
        cfg.out_width, cfg.out_height = RES_PRESETS.get(str(res).strip().lower(),
                                                        (cfg.out_width, cfg.out_height))
    return cfg
