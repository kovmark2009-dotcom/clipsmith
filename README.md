# 🎬 ClipSmith

Turn a long video (podcast, interview, stream, talk) into a handful of ranked,
captioned, vertical **9:16** clips — the way OpusClip / WayinVideo / Vizard do,
but running **entirely on your own machine**. No cloud APIs, no per-clip fees.

Everything is local:
- **Transcription** — [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (CPU, int8)
- **"What's viral" ranking** — your **local LLM** via [LM Studio](https://lmstudio.ai) (OpenAI-compatible), scored on a hook / flow / value / trend rubric
- **Face-follow reframing** — OpenCV YuNet (tiny CPU face detector); on gaming content
  it **auto-detects your facecam PIP** and switches to the facecam-over-gameplay split
  layout by itself (the way Clips Kitty's trained "webcam" detector does — no torch, no
  drawing, just face geometry: a small face tucked in a corner whose camera stays put)
- **Punchy captions** — 1–2 word bursts, single color, the word being spoken pops slightly bigger
- **Viral text hook** — a 5–10 word banner burned near the TOP of every clip, always
  written as a **QUESTION** (`HE ACTUALLY TRIED THAT?`) or a **bold CLAIM**
  (`NOBODY SURVIVES THIS LOBBY`) that teases the moment without giving it away. Drawn
  the way the big clipping channels draw it: heavy **Archivo Black**, ALL CAPS,
  off-white letters with a thick black outline and a soft shadow, **no background box**,
  and **two keywords coloured** — one green, one yellow (measured off real top Shorts,
  not guessed)
- **Chat-going-wild overlay** — real VOD chat messages from the spike shown as small
  bubbles on screen (Twitch VOD sources only)
- **Campaign watermark** — when the campaign's rules link a logo and say where it
  goes ("top right corner, small"), the link is fetched once, checked that it is a
  real picture, and burned in at that corner on every clip — width and opacity read
  from the wording, all of it editable in the rules panel before the run
- **Hook intelligence** — every clip's opening is classified into the pattern the
  measured data says wins (**showcase / number / contrarian / expert / imperative**)
  and flagged when it is the weakest kind (**story-setup** openers), and each clip
  ships with **two alternate hooks**: one click re-renders that clip with the new
  banner and the body untouched — the way clippers A/B an opening instead of re-cutting.
  Clips past 60 s get flagged against the 30-45 s viral band, hashtag lists run
  8-12 (niche + broad, the mix viral posts actually use), and the results screen
  carries the measured posting slots
- **Engagement layer** — a slow cinematic **push-in** on the speaker, an animated
  hook banner (bounce-in), a bottom **progress bar** that fills with playback, an
  outro **"FOLLOW for part 2" call-to-action** card, and an auto **background-music
  bed + whoosh/impact sound effects** synthesised locally (numpy — no downloads, no
  licensing). Every piece is a switch (`CLIPSMITH_AUTOZOOM` / `_PROGRESS` / `_CTA` /
  `_MUSIC` / `_SFX`) and each degrades gracefully if a filter can't run.
- **Live mode** — in the web UI (**Twitch live** tab) or `clipsmith watch <channel>`:
  search a channel (the box shows whether they are **live** right now), sit on the
  live chat (anonymous IRC, no login) and catch the hype spikes as they happen. With
  auto-clip on it also records the live picture and **renders a clip of each spike
  seconds after chat calms down** — no VOD needed; or just note the timestamps and
  cut them from the VOD afterwards
- **Clip library** — every clip ClipSmith has ever rendered (live spikes and VOD
  runs) stays indexed under the **🎞 Library** button in the top bar: playable,
  downloadable one-by-one or as a zip, **sortable by day or grouped by creator**,
  and all still there after you close and restart the app — the index is scanned
  straight off the disk, and the post buttons work off it too
- **Cut + reframe + burn-in** — one ffmpeg pass per clip, high-quality x264 CRF 18,
  export at **720 / 1080 / 1440** (9:16) via `CLIPSMITH_RES` / `--res`
- **Post it when it's done** — one click sends a finished clip to **YouTube** (Shorts),
  **TikTok** and **Instagram Reels** with the hook as the caption, using each platform's
  official API and your own OAuth app. Every one of them is optional and its buttons
  stay hidden until you add the keys — see *Uploading to YouTube* / *Posting to TikTok* /
  *Posting to Instagram* for what you have to click and what each API refuses to do

## Requirements
- Windows / Linux / macOS with **ffmpeg** and **ffprobe** on PATH
- **Python 3.12** (managed via [uv](https://docs.astral.sh/uv/) — the project pins `>=3.12,<3.13`)
- **LM Studio** running with the local server enabled and a model loaded
  (default `qwen/qwen3.8-27b`; the small MoE `qwen/qwen3.6-35b-a3b` is much faster)
- No NVIDIA GPU required — all ML runs on CPU (a ~12-core CPU + 64 GB RAM is plenty)

## Install
```powershell
cd clipsmith
uv sync            # creates .venv (Python 3.12) and installs everything
```

## Use

### Web UI
```powershell
uv run clipsmith serve
# opens http://127.0.0.1:8080 in your browser
```
A local, OpusClip-style page with four source tabs — **📼 Video / URL**,
**📥 Drive** (a Google Drive folder as an upload inbox — see
[Drive inbox](#drive-inbox-a-folder-you-can-upload-to-from-anywhere)),
**🔴 Twitch live** and **🏆 Campaigns** (see
[Campaign boards](#campaign-boards-what-to-clip-for)). On the video tab: paste a
YouTube/podcast/Twitch-VOD URL or
**drag-drop a video file**, hit **Get clips**, then **pick the section** you want on a draggable
timeline (with a scrub-able preview for local files, and playhead "set from/to"
buttons). In the picker you also choose **framing**. Under *Auto framing*:
**👤 Face tracking** (the 9:16 crop glides after the speaker's face — and on gaming content it auto-finds your facecam PIP
and stacks it over the gameplay, no drawing needed) or **🎬 Action tracking** (nothing
to draw: it diffs the frames, finds where the pixel motion is — fights, cars, plays —
and pans the 9:16 window to it, smoothed so it glides instead of snapping). Under
*Manual control*: **🎯 Draw a region** (a fixed
9:16 box on a frame of your section — ideal for gameplay footage where face tracking
would lock onto the facecam instead), or **🔀 Facecam + gameplay** (**split layout**: box
your face cam and the gameplay on two frames — the face cam fills the top third of
the 9:16 output, the gameplay the bottom two-thirds, the classic gaming-clip look;
a **live composite preview** shows the exact final 9:16 result as you drag the boxes,
and **⇄ Swap panels** flips them if they landed the wrong way round).
A **Content style** dropdown (Auto / Gaming / Talking) tunes moment detection; Auto
sniffs the transcript. Watch the live progress
stepper (transcribe → find moments → AI score → render), then browse ranked vertical
clip cards with inline playback, a 0–99 score badge, hook/flow/value/trend bars,
auto titles + hashtags, and one-click download (plus **⬆ YouTube** on each card once
you've connected a channel — see [Uploading to YouTube](#uploading-to-youtube)).
The model picker is populated live
from your running LM Studio server. Light/dark theme included.

Flags: `--port 8080`, `--no-browser`, `--tailnet` (see below), `--host` to bind some
other interface explicitly, and `--gradio` for the older minimal UI.

### Using it from your phone
By default the server binds `127.0.0.1`, so nothing else — not your own phone — can
reach it. `--tailnet` changes that without opening your Wi-Fi:

```powershell
uv run clipsmith serve --tailnet
```

It binds every interface but answers **only** loopback and `100.64.0.0/10`, the range
Tailscale hands out, refusing everything else with a 403 before any route runs. So
the phone reaches it over Tailscale's encrypted network while the Wi-Fi stays shut,
and it works when you are away from home too. Setup:

1. Sign in to Tailscale on the PC (`tailscale up`) and install the app on the phone
   with the same account. `tailscale ip -4` prints the address to type.
2. Start ClipSmith with `--tailnet`. The startup log prints the phone URL once a
   `100.x` address exists.
3. Let it through Windows Firewall once, from an elevated PowerShell. Scope it to the
   Private profile — that is the profile Tailscale's adapter gets, while your Wi-Fi
   here is Public, so this does not open the Wi-Fi:
   ```powershell
   New-NetFirewallRule -DisplayName "ClipSmith (tailnet)" -Direction Inbound -Action Allow `
     -Protocol TCP -LocalPort 8080 -Profile Private -Program "C:\path\to\clipsmith\.venv\Scripts\python.exe"
   ```

The app has no login, so treat the gate as the whole defence: anyone whose address
passes it can start jobs and post clips. Turning `--tailnet` off (or
`CLIPSMITH_TAILNET=0`) puts it back to this machine only.

One thing stays on the PC: **connecting an account**. Google, TikTok and Instagram
only accept a consent redirect back to `localhost`, so a phone cannot finish that
sign-in — ClipSmith says so instead of sending you to a `redirect_uri_mismatch` page.
Everything already connected works from the phone.

### CLI
```powershell
uv run clipsmith run "C:\videos\podcast.mp4" -n 5
uv run clipsmith run "https://www.youtube.com/watch?v=XXXX" -n 3 --whisper medium
uv run clipsmith run talk.mkv -n 4 --min 25 --max 60 --threshold 60 --no-emojis
uv run clipsmith run "https://twitch.tv/videos/123" -n 5 --from 1:00:00 --to 2:00:00
uv run clipsmith run stream.mp4 --style gaming --no-editor
```
`--from` / `--to` restrict processing to a time range (the web UI does the same
visually with the section picker) — a 3-hour VOD clipped from `1:00:00` to
`2:00:00` only transcribes-scores that hour. The cut is a lossless stream-copy
when the codec allows it (URL downloads of a section use yt-dlp range downloads,
so a 10-minute pick from a 3-hour VOD downloads ~10 minutes, not the whole thing),
and clip timestamps in cards/reports are shown in original-video time.
`--style gaming|talking` overrides the auto-detected content style; `--no-editor`
skips the LLM editor re-cut pass.
Output lands in `work/<timestamp>-<name>/`:
```
clips/clip_01.mp4 …      the finished vertical clips
report.html              open in a browser: playable cards with scores + metadata
clips.json               machine-readable results (scores, breakdown, titles, hashtags)
transcript.json …        intermediate stage artifacts for debugging
```

### Live mode (catch the hype while the stream is live)
ClipSmith joins the channel's chat **anonymously** (`justinfan…` — no account, no
OAuth), stamps the clock every time chat goes off (message rate + hype-emote
density measured against that channel's own rolling baseline), and turns each spike
into a finished clip.

**In the web UI** — the **🔴 Twitch live** tab: start typing a channel name and a
dropdown appears with a **LIVE / OFFLINE** badge (plus viewer count and stream title
if you've connected the official API). Pick **Listen for** — 10 min / 30 min /
1 hour / **Until I stop it** — and hit **Start watching**. Each 🔥 spike shows up with
its timestamp as chat calms down.

With **Auto-clip every spike** ticked (the default) ClipSmith *also* records the live
picture, so seconds after chat settles it cuts that moment — **15 s before chat
starts going off, 10 s after it calms down** (`CLIPSMITH_LIVE_PRE` / `_POST`) — and
runs it through the normal pipeline: 9:16 reframe, hook, captions, and the **real
chat bubbles it watched during that spike**. That whole window is what you get: the
clip is not trimmed down to a shorter slice of it (`CLIPSMITH_WHOLE_CLIP=0` lets the
moment-detector pick a shorter cut inside the window instead). The **Clips from this live** panel
counts them (`3 clipped · 1 more rendering`), every card plays inline and has its own
**⬇ Download**, and **⬇ Download all** zips the lot. The recording is a stream copy
into a rolling 20-minute buffer of ~10 s MPEG-TS segments (`CLIPSMITH_LIVE_BUFFER`),
so disk use stays flat however long you watch and a cut costs no quality.

Untick auto-clip and nothing is recorded: ClipSmith only notes the timestamps, so
after the stream you paste its **VOD link** (plus an offset in seconds if you started
watching partway in) and **✂ Clip the spikes** cuts exactly those windows.

**TikTok live** works from the 🎵 card on the same tab: paste the room link and
**Start recording**. There is no embed and no public chat API for TikTok, so the
picture comes from the recorder itself — the **buffer view** plays the rolling
MPEG-TS buffer back over HLS (the same bytes **✂ Clip now** cuts from), and chat
rides TikTok's guest WebSocket feed. Two things bite on a fresh machine, and the
watch screen now says so right under the player when they do:

- **ffmpeg *and* ffprobe on PATH.** The recorder is a stream copy into ~10 s
  segments and each segment is measured with ffprobe before it joins the buffer;
  without either, nothing lands on disk and the buffer view has nothing to play.
- **Your TikTok login cookies, for rooms that refuse guests.** Age-restricted
  rooms — and machines TikTok has fingerprint-blocked — answer a guest lookup
  with "not live" even while the stream plainly is, and the guest chat feed gets
  blocked the same way. Sign in to TikTok in the browser, copy the `sessionid`
  and `tt-target-idc` cookies, and put them in `.env` as
  `CLIPSMITH_TIKTOK_SESSIONID` / `CLIPSMITH_TIKTOK_IDC` (see `.env.example`).
  On your own account these are your session cookies; treat them like a password.

**From the CLI:**
```powershell
# 1. while the stream is LIVE, watch chat and record the hype spikes
uv run clipsmith watch <channel> -m 120 -o live_spikes.json
#    prints each spike as it happens (🔥 spike 12:04–12:19 …)

# 2. after the stream, clip exactly those windows from the VOD
uv run clipsmith run "https://twitch.tv/videos/<id>" --spikes live_spikes.json --style gaming
```
`watch` connects anonymously (`justinfan…`, no account/OAuth), scores each 2 s bin
by message-rate + hype-emote density against the stream's own rolling baseline, and
writes the spike windows. Spike times are seconds-since-you-started-watching, so
start at (or note your offset from) the stream start so they line up with VOD time.
Anonymous IRC is rate-limited on very large channels (10k+ viewers), so you may see
a sampled subset of chat there.

The channel search needs no account: the channel page's `og:` tags say whether the
channel exists, and Twitch serves a live thumbnail for streaming channels (everyone
else gets redirected to its `404_preview` placeholder), which is a dependable
LIVE/OFFLINE check with no API at all. If you register a free app at dev.twitch.tv
and add these to `clipsmith/.env`, the box uses the official Helix API instead and
gains real prefix search (several channels per keystroke) + live viewer counts:
```
CLIPSMITH_TWITCH_CLIENT_ID=xxxx
CLIPSMITH_TWITCH_CLIENT_SECRET=xxxx
```

## Clip library (every clip you've made, still here after a restart)
Clips are rendered into `work/` and never deleted — but the live-session registry
that serves them lives in memory, so closing ClipSmith used to make yesterday's
live clips invisible even though the mp4s were right there. The **🎞 Library**
button in the top bar fixes that: it scans `work/` on demand and lists **every
finished clip on disk** — live spikes and VOD runs alike — newest first, each
card playable inline with its score, hook, hashtags and a **⬇ Download**.

- **Sort by day or by creator** — the dropdown sorts newest/oldest, or groups the
  whole shelf into per-creator sections (each with its own **⬇ Download all**).
  A live session's creator is the channel it watched; a VOD run's is what the
  source actually was (the yt-dlp uploader/channel when there is one, else the
  recording's name — `Lacy_02-10-16_1350_bonus.mp4` files group under `Lacy`).
- **Filter** All / 🔴 Live / 📼 VOD, and **⬇ Download all** zips the current view
  (entries keep their folder paths, so nothing collides; 200 clips max per zip).
- **It survives restarts** — the index is the disk, not a registry, so clips from
  any past session play, download and **post** (the same YouTube/TikTok/Instagram
  buttons) long after the watch that made them is gone from memory.

Nothing is moved, copied or deleted — the library is a read-only index over the
`work/` tree you already have.

## Drive inbox (a folder you can upload to from anywhere)
The PC only ever sees files you hand it, and a 2 GB recording does not fit in an
email. So one Google Drive folder becomes ClipSmith's inbox: drop a recording into
it from your laptop, phone or the PC itself, and the **📥 Drive** tab lists it a
moment later. **Pull** brings it down into `work/drive/` with a live progress bar,
and when it lands the normal section picker opens on it — same probe, same framing
choices, same run.

**Connect Drive** reuses the same Google OAuth client as the YouTube uploads (no
second app to register), so the only setup is enabling the Google Drive API on that
project and adding `http://localhost:8080/oauth/drive` to its redirect URIs. The
connection is **read-only**: ClipSmith can list that folder and download a file from
it, and can never delete, move or rename anything in your Drive.

**Videos inside a zip are readable without downloading the archive.** A zip keeps
its file table at the end of the file, so ClipSmith range-reads the last 256 KB,
lists what is inside, and then fetches only the one video you picked by its own byte
range and inflates it. A 1 GB archive costs 256 KB to open and one member's size to
pull. Zip64, encrypted entries and anything not stored/deflate are refused with a
reason rather than attempted.

Asking for a file that is not inside the folder you chose is refused, and a member's
name is treated as data, never as a path.

**⚡ Clip whole** is the unattended path: on a loose video it pulls the file if it is
not on this machine yet and then runs the entire recording past the AI without stopping
at the section picker. On an **archive** it means the archive — every video inside it,
one after another, each pulled only when its own turn comes. They never overlap:
transcription and rendering are CPU-only here, so two at once would only make both
slower and mix their progress into one ring. A video that will not download, or a run
that fails, is reported and skipped; the rest of the batch carries on, and a **Stop**
button in the banner ends the queue (the run already going keeps going).

## Campaign boards (what to clip for)
Content Rewards pays you per 1,000 views on clips you post for a brand or a creator.
The **🏆 Campaigns** tab shows the ones worth clipping right now, ranked by someone
else so you don't have to dig: [Rasal Tech Solutions](https://rasaltechsolutions.com/clipping-campaigns)
publishes free boards — **overall top 10**, **gaming** and **streamers/creators** —
scored on rate per 1K, how much budget is still unpaid, how many clippers are already
in, and freshness. Rebuilt hourly.

Click a row and ClipSmith opens that campaign's **own page on contentrewards.com** and
pulls out what actually decides whether you get paid:

- the rate per 1K **per platform** (TikTok / Instagram / YouTube…), plus min and max payout
- total budget, what's left, deadline
- the creator requirements paragraph (who they want: niche, audience country, size)
- the **approval rules** — "Vertical 9:16, 10 to 30 seconds", "English captions",
  "No AI voices", "switch on the paid-promotion label"…

**🎯 Campaign rules**, right under **Get clips**, is where those requirements go to work.
Paste whatever the campaign says — off its brief, off Whop, out of a Discord post — and
hit **Read the rules**. It becomes the settings the run uses: clip length, export size,
gaming vs talking detection, the outro call-to-action, background music on or off, how
many clips, a brand the caption has to mention. Your local model does the reading; when
LM Studio isn't answering it reads the plain wording itself, and a number that appears
nowhere in the text is thrown away rather than obeyed. A brief that never mentions one of
those is left exactly as you had it — the campaign not saying something is not a rule.
Real briefs are mostly about the account rather than the file ("no NSFW", "no other
brands", "0.75% engagement to be approved"), and that part is kept as a note instead of
being forced into a setting it does not fit.

What it understood shows up as small editable controls — change "max 30 s" to 20 and the
run follows. A watermark the brief links to gets the same treatment: the picture link,
the corner it named (or bottom-right when it named none), the width percent and the
opacity percent all show up as controls, and the run burns the image in at that spot
on every clip. **clear** puts your own settings back exactly as they were. The rules apply to
whatever you clip next, **including a recording pulled from the Drive inbox** (a Drive clip
runs through these same settings), so read them once and then work the archive; the Drive
tab shows a **🎯 Campaign rules in use** line so you can see that before a batch starts.

Then every finished clip is measured against those rules. Each card carries
**✓ eligible**, **⚠ check first** or **✕ not eligible — runs 41 s, they want at most
30 s**, and a strip above the grid counts how many qualify. A required hashtag the clip
didn't think of gets added to it (marked ✓) so the copy and post buttons carry it too —
and when the campaign wants that tag *first* in the list, it goes first. "Mention the
brand in the caption" is checked against the title and tags that would actually be
posted, so a clip whose caption never says the name comes up **⚠ check first**.
What no setting can cover — the paid-promotion label, a follower minimum, whose footage
it is, a deadline — is listed under **Still yours to do** with a tick box, and if the
campaign wants something ClipSmith structurally cannot do (a horizontal file, no
captions) it says so instead of pretending the clip qualifies.

**✂ Clip for this** jumps to the video tab with the brief's own wording already in that
box and reads it, so a campaign from the board and a requirement you copied off Whop end
up in the same place. The rules stay on screen as a note either way, so you can check
them before you submit.

Same thing without the browser:
```powershell
uv run clipsmith campaigns                       # best gaming campaigns right now
uv run clipsmith campaigns --board streamers
uv run clipsmith campaigns --board overall
uv run clipsmith campaigns --brief 3             # rates + every approval rule for row 3
uv run clipsmith campaigns --brief "https://contentrewards.com/c/campaigns/<id>"
```

**No account, no key, nothing is ever sent back.** Both sites are public HTML, so this
is a plain read (cached in `work/campaigns/` for an hour, since the boards only rebuild
hourly); `--refresh` re-reads now. ClipSmith never logs in, never submits a clip and
never posts to either site — you still upload the clip to TikTok/YouTube yourself and
submit it on Content Rewards, which is where the payout happens.

Honest limits: the free boards show 12 rows per niche and 10 overall (their full
directory is a paid product, and ClipSmith deliberately doesn't touch it); if the
boards' markup changes, the tab reports it and everything else keeps working; and the
rank is *their* score, not a promise — read the rules before you spend an hour clipping.

**Why not the Whop API?** Content Rewards runs its seller side on Whop, and the Whop
API is a *seller's* API: with a key you can read your own store's products, members,
license keys, payments and chat. Campaigns you can clip are buyer-side listings, and
there is no endpoint for them — no campaigns, no requirements, no submissions, no
earnings. So there is nothing to connect: the public pages above already give the
campaign list *and* the full requirements, which is everything the Whop API could have
added except your own payout history.

## Uploading to YouTube
ClipSmith can push a finished clip straight to your channel instead of you downloading
it and dragging it into YouTube Studio. It uses the official YouTube Data API with your
own OAuth credentials, so the upload comes from *you* — nothing is shared with anyone.

**One-time setup (~5 minutes, all on Google's side):**
1. <https://console.cloud.google.com/> → create a project (any name).
2. *APIs & Services → Library* → enable **YouTube Data API v3**.
3. **Google Auth Platform → Audience** (the console moved this out of *APIs & Services*;
   <https://console.cloud.google.com/auth/audience> goes straight there) → **External**,
   fill in the app name and your email, then **Test users → Add users** and add your own
   Google address. Skipping that last bit is what produces **`Error 403: access_denied`**
   on the consent screen — the account clicking Connect has to be on that list.
4. **Google Auth Platform → Clients → + Clients** → application type **Desktop app**.
   Tick *Use this client for an AI-powered agent* if you plan to have an agent push the
   uploads — it is a label only and grants nothing extra. Copy the client id and secret.
5. Put them in `clipsmith/.env`:
   ```
   CLIPSMITH_YT_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
   CLIPSMITH_YT_CLIENT_SECRET=xxxxxxxxxxxx
   CLIPSMITH_YT_PRIVACY=public        # or unlisted / private
   CLIPSMITH_YT_CATEGORY=20           # 20 = Gaming, 24 = Entertainment
   ```
6. On that same client page, under **Authorized redirect URIs → Add URI**, put exactly
   what the UI shows — `http://127.0.0.1:8080/oauth/youtube` (whatever port you serve
   on). `http`, `127.0.0.1`, no trailing slash, or Google answers `redirect_uri_mismatch`.

**Connect:** the bar under the URL box shows **⬆ Connect YouTube** (also on the results
and live screens, or `clipsmith youtube connect`). Your browser opens Google, you pick the
account *and the channel*, and Google sends it back to ClipSmith, which keeps the refresh
token in `work/youtube.json`. `clipsmith youtube status` and `youtube channels` tell you
what it sees.

**Upload:** **⬆ YouTube** on any clip card (or
`clipsmith youtube upload work\<job>\clips\clip_01.mp4 -t "Title" --tags "gaming,clip"`).
The title and the hashtags from the card go in as the title and description; a 9:16
clip under 3 minutes becomes a Short on YouTube's own side.

What the API will and won't do, so you're not surprised later:
- **100 uploads a day** per project (a dedicated quota bucket — the rest of the API's
  10,000 units/day barely moves). Plenty for clipping, not a bulk-posting pipeline.
- **Creating a channel is not an API feature.** Make the channel once in
  [YouTube Studio](https://studio.youtube.com) (Settings → *Add or create channel*),
  then ClipSmith can post to it. Renaming/describing an existing channel works
  (`channels.update`), creating one does not.
- **Several channels, one click apart.** Google fixes the target inside the *token*
  (`videos.insert` posts to "the channel associated with the request"; there is no
  "upload to channel X" parameter), so ClipSmith keeps one token per channel and the bar
  lists them all: the **bold** one is where uploads go, click another name to switch,
  **+ add channel** connects one more (pick it on Google's page), and **×** drops one.
  Every channel you can reach — several under one Google account, or channels on
  different accounts entirely — ends up in `work/youtube.json` side by side.
- While the consent screen is in **Testing**, Google expires refresh tokens after
  **7 days**, so you'll need to click Connect once a week. Publishing the app (even
  unverified) stops that.
- An unverified project can upload publicly — you are *not* forced to upload as private.
  Google may audit the project for API compliance; the audit is about how the app uses
  the API, not about your videos.
- If your channel is a **brand account you manage for someone else** (you're a manager,
  not the owner), the YouTube APIs refuse the request — the owner has to connect.
- Uploads are the only write the app can do here: it asks for `youtube.upload` +
  `youtube.readonly` (readonly is just so it can list your channel names).

## Posting to TikTok
Same idea as YouTube: your own OAuth app, the clip goes out as you, and the buttons
stay hidden until the keys are in `.env`. The video bytes go **straight from this PC to
TikTok** — no web server, no public URL, no tunnel.

**One-time setup (~10 minutes, all on TikTok's side):**
1. <https://developers.tiktok.com/> → sign in with *your* TikTok account →
   **Create an app**.
2. Name it anything. For **Redirect URI** enter exactly
   `http://127.0.0.1:8080/oauth/tiktok` (the port must match the port you open the UI
   on). Leave the webhook empty.
3. On the new app: **Add product → Content Posting API** and request the *Upload video*
   use case. It is normally granted right away, which puts the app in "Advanced mode".
4. Copy the **Client key** and **Client secret** into `clipsmith/.env`:
   ```
   CLIPSMITH_TT_CLIENT_KEY=awdcsx12ab34cd56
   CLIPSMITH_TT_CLIENT_SECRET=xxxxxxxxxxxx
   CLIPSMITH_TT_MODE=draft              # see the audit note below
   ```
5. Click **♪ Connect TikTok** in the UI (or `clipsmith tiktok connect`). Approve it in
   the browser tab — ClipSmith keeps the tokens in `work/tiktok.json`; delete that file
   to disconnect. `clipsmith tiktok status` and `tiktok options` show what the account
   is actually allowed to do.

**Post:** **♪ TikTok** on any clip card, or
`clipsmith tiktok post work\<job>\clips\clip_01.mp4 -c "caption #hashtags"`. The hook
title + hashtags go in as the caption (TikTok has no separate hashtag field — they are
just words in the caption).

What the API will and won't do — this is the part worth reading before you set it up:
- **Until TikTok audits the app, every post is forced to `SELF_ONLY`** — i.e. posted
  but visible only to you — and at most **5 accounts** may post through an unaudited
  app per 24 h. This is enforced on their server; no setting here gets around it, and
  asking for `PUBLIC` just returns an error (ClipSmith catches it and says so).
- The **audit** wants a public URL you own that shows the app, a demo video of the
  whole flow, and its guidelines say the app should serve a wide audience — a private
  uploader for your own channel is a gray area. So the honest default is
  `CLIPSMITH_TT_MODE=draft`: the finished clip lands in the app's **TikTok inbox** on
  your phone and you tap Post there. Same caption, same file, one tap, and it works
  today without any audit. (Max 5 pending drafts per 24 h.)
- A creator is capped at roughly **15 API posts a day**, shared across every app they
  use — so ClipSmith, a scheduler and the TikTok app itself all draw from one budget.
- File limits: ≤ 4 GB and ≤ 10 min, uploaded in 5–64 MB chunks. A 1080×1920 CRF-18 clip
  is nowhere near that.
- Caption: 2200 characters. No scheduling, no deleting, no editing a post afterwards —
  those are not exposed by this API at all.

**So how do I actually get a clip in front of people today?** In this order:

1. **YouTube Shorts** — the only platform where ClipSmith can publish *publicly* with no
   audit and no manual step. See *Uploading to YouTube*.
2. **TikTok draft → you tap Post** (the default). ClipSmith cuts it, writes the caption
   and uploads it; it shows up in the app's inbox, you press Post and pick *Everyone*.
   One tap, and the clip is public from its first second.
3. **Post it by hand** — download the clip, share it to your phone, paste the caption
   (the **Copy title** button on the card puts title + hashtags on your clipboard).
4. **TikTok `SELF_ONLY` → flip it to public afterwards** — people do this in the app, and
   it works, but it is the worst option here: this API has no edit/privacy/delete
   endpoint so the flip is manual anyway, the clip spends its first hours unlisted, and
   you have a private post sitting on your profile. Draft mode gives you the same single
   tap without any of that.
5. **Instagram has no private option at all** — anything the API publishes on a
   professional account is public immediately, so there is nothing to flip. Until the
   upload path works for your app, use option 3 for Reels.

## Posting to Instagram
Finished clips go out as **Reels**, through Meta's official Content Publishing API.

**One-time setup (~10 minutes):**
1. **Your Instagram account has to be professional** — Business or Creator. In the
   Instagram app: *Settings → Account type → Switch to professional account*. A personal
   account cannot be published to by any API, at any permission level.
2. <https://developers.facebook.com/> → **Create app** → type **Business**.
3. On the app: **Add product → Instagram**.
4. *App settings → Advanced* → **Valid OAuth Redirect URIs** → add exactly
   `http://127.0.0.1:8080/oauth/instagram`.
5. *App roles* — your own Facebook user is already an **Administrator** of your app,
   and that is what lets it post to your own account while the app sits in
   **Development mode**. No App Review, no Business Verification, for your own account.
6. Put the **App ID** and **App Secret** in `clipsmith/.env`:
   ```
   CLIPSMITH_IG_CLIENT_ID=1234567890123456
   CLIPSMITH_IG_CLIENT_SECRET=xxxxxxxxxxxx
   ```
7. Click **◎ Connect Instagram** (or `clipsmith instagram connect`) and approve. The
   60-day token goes in `work/instagram.json`; ClipSmith refreshes it automatically
   while you keep using it.

**Post:** **◎ Instagram** on any clip card, or
`clipsmith instagram post work\<job>\clips\clip_01.mp4 -c "caption #hashtags"`.

What the API will and won't do:
- **Getting the file there is the awkward part.** The classic flow is a *pull* API: you
  hand Meta a `video_url` and *their* servers download it, so the clip has to sit on a
  public HTTPS URL. The newer **resumable upload** streams the bytes from your machine
  instead — no web server — but Meta only enables it for apps that log in with
  **Facebook Login for Business**. ClipSmith tries the resumable path first and falls
  back to `video_url` using `CLIPSMITH_IG_PUBLIC_BASE=https://your-host/clips/`. If
  neither is available yet, TikTok is the easier of the two to get working.
- The account must be **professional**, and the API can only post to accounts that
  approved your app — your own, in Development mode. Posting to *other people's*
  accounts needs App Review + Business Verification.
- About **100 API posts per account per 24 h** (Meta's docs say 50 in one place and 100
  in another; their `content_publishing_limit` endpoint is the truth).
- Reels: 3 s – 15 min, ≤ 300 MB, up to 1920 px wide. Caption 2200 characters, up to 30
  hashtags.
- Publishing is two-step (create a container, wait for it, then publish). A post can
  return an id and still never appear if you publish before the container says
  `FINISHED`, so ClipSmith polls it and turns `ERROR`/`EXPIRED` into a real message.
- `CLIPSMITH_IG_SHARE_FEED=1` also puts the Reel in the Feed tab;
  `CLIPSMITH_IG_AI_LABEL=1` asks Instagram to label the clip as AI-generated.

Neither TikTok nor Instagram exposes "make an account", "change my bio" or "read my
DMs" here, and ClipSmith only ever posts the exact clip you click — there is no
auto-post timer that can fire on its own.

## How it decides what's "viral"
Moment detection borrows the signal stack the big clipping sites use, adapted to
run fully local:

1. **Style-aware cheap pre-scoring** of every candidate window:
   - **Audio z-spikes** — loudness measured against the *stream's own* ±30 s
     baseline (a scream in a quiet game pops as much as a hype call in a loud one)
   - **Speech rate**, hype/hook vocabulary, laughter, exclamations
   - **Twitch VOD chat velocity** — ClipSmith replays VOD chat from Twitch's public
     API and counts msgs/sec + Pog/emote density per 5 s bin. A chat spike is the
     single strongest "something just happened" signal for streams (this is what
     Eklipse/VPE/Outplayed key on). Non-Twitch sources simply run without it.
     Chat windows also **seed their own candidates** around the biggest spikes —
     the pure-gameplay moments where the streamer barely says anything and
     speech-boundary windows would never look.
2. **LLM rubric scoring** — each candidate 0–25 on **Hook / Flow / Value / Trend**
   (0–99 total) with the measured signals included in the prompt, using a
   *talking-content* or *gaming* rubric depending on style. The gaming rubric
   ranks event + big reaction above pure-skill plays — unless the play carries
   explicit stakes (1v5, record, prize), which is the only way skill alone travels.
3. **Editor pass** — one global LLM call that sees the top candidates as
   timestamped sentences and re-cuts them like a head editor: start on the hook
   line (no warm-up), end on the payoff, drop near-duplicates. For gaming it cuts
   the way viral stream clips are cut: open **mid-tension**, treat the **reaction
   as the payoff** (end on the scream/laugh, not the kill feed), aim for 15–30 s —
   the length band the all-time top Twitch clips live in. Falls back to the
   first-pass cuts automatically if the model misbehaves.

4. **Focus mix (gaming)** — every candidate is tagged *gameplay* (chat spike + audio
   spike + action vocabulary → the PLAY is the hook) or *streamer* (laughter,
   exclamations, fast commentary → the PERSON is the hook). Final selection
   alternates the two so you get a mix of clutch-play clips and reaction clips
   instead of five talking-head moments.

The LLM also writes per-clip metadata: a clicky title, description, hashtags — and
the **text hook** (next section). Clips from Twitch VODs additionally get the
**chat overlay**:
the actual messages from the hottest 5 s bins inside the cut, shown one bubble at a
time — flat-chat clips get none, so the hype is never faked.

## The hook banner
The 2–3 words at the top of every viral stream clip are the reason it gets watched
past the first second, so ClipSmith writes and draws them the way the big clipping
channels actually do it — measured off real top-performing Shorts frame by frame,
not guessed.

**What it says.** 5–10 words, never more than 68, and always one of the two things
that stop a thumb: a **question** (`HE ACTUALLY TRIED THAT?`) or a **bold claim**
(`NOBODY SURVIVES THIS LOBBY`). Not a summary, never the payoff, never a repeat of
the first spoken line, and never cut mid-word — a hook that runs long is re-wrapped
or re-written, not truncated. If the model returns something weak (too short, an
echo of the transcript, profanity), it is rejected and rebuilt from the clip's own
words.

**How it looks.**

| | |
|---|---|
| face | **Archivo Black** (bundled, OFL) — heavy and *non-condensed*, the weight class these banners use. Burned in via libass, so it is the same font on every machine |
| case | ALL CAPS, tight tracking, up to two lines |
| letters | off-white `#F9F0EC` — pure white reads as a compression artefact on a busy frame |
| outline | black, ≈ 11 % of the cap height, plus a soft dark drop shadow (`BorderStyle 1`) — **no background box**, which is what the reference clips use |
| keywords | **two** words coloured: one green `#29FF30`, one yellow `#FFFF31`. The model names them (`"highlight": ["1 hp", "enemies"]`), so a two-word span like `1 HP` is coloured as one run; when it doesn't, a fallback picks a number → a power word (`LEAKED`, `BANNED`, `1 HP`, `IMPOSSIBLE`…) → a hype word, and never an article or a preposition |
| size | auto-fitted to the line: 88 px for a short hook, shrinking to 48 px, going to two lines before it gets small, and never overflowing the safe margins |
| motion | a 230 ms pop-in (35 % → 112 % → 100 %) so the banner lands on the first frame |

`CLIPSMITH_HOOK_PLATE=1` switches to the other native style instead — dark text on a
translucent white rounded plate (`BorderStyle 3`), which is what TikTok's own caption
tool draws. The plain outlined look is the default because that is what the channels
with the biggest reach use.

## Configuration
Copy `.env.example` to `.env` and tweak, or pass CLI flags (flags win).

| Env var | Default | Meaning |
|---|---|---|
| `LMSTUDIO_BASE_URL` | `http://localhost:1234/v1` | LM Studio server |
| `CLIPSMITH_MODEL` | `qwen/qwen3.8-27b` | scoring/metadata model |
| `CLIPSMITH_WHISPER_MODEL` | `small` | tiny/base/small/medium/large-v3 |
| `CLIPSMITH_MAX_CLIPS` | `5` | clips to produce |
| `CLIPSMITH_CLIP_MIN` / `_MAX` | `20` / `75` | clip length bounds (s) |
| `CLIPSMITH_SCORE_THRESHOLD` | `0` | drop clips scoring below this |
| `CLIPSMITH_EDITOR` | `1` | global LLM re-cut pass (hook-first starts, payoff ends) |
| `CLIPSMITH_EDITOR_CANDIDATES` | `12` | how many top candidates the editor pass sees |
| `CLIPSMITH_EMOJIS` | `1` | contextual caption emojis |
| `CLIPSMITH_AUTOFACECAM` | `1` | auto-detect the facecam PIP on gaming content → split layout |
| `CLIPSMITH_RES` | `1080` | export preset `720`/`1080`/`1440` (9:16 → …×1280/1920/2560) |
| `CLIPSMITH_AUTOZOOM` | `1` | slow push-in on the speaker during each clip |
| `CLIPSMITH_PROGRESS` | `1` | bottom progress bar |
| `CLIPSMITH_CTA` | `FOLLOW for part 2` | outro call-to-action text (blank = off) |
| `CLIPSMITH_MUSIC` / `_SFX` | `1` | local background-music bed + whoosh/impact |
| `CLIPSMITH_HOOK_PLATE` | `0` | dark plate behind the hook banner (0 = plain outlined text, the channel look) |
| `CLIPSMITH_LIVE_PRE` / `_POST` | `15` / `10` | auto-clip: seconds taken before a chat spike starts / after chat calms down |
| `CLIPSMITH_LIVE_BUFFER` | `20` | minutes of live video kept on disk while auto-clipping |
| `CLIPSMITH_WHOLE_CLIP` | `1` | a spike window is kept whole (0 = let moment detection pick a shorter cut inside it) |
| `CLIPSMITH_TIKTOK_SESSIONID` / `_IDC` | *(empty)* | your TikTok login cookies (`sessionid`, `tt-target-idc`) — age-restricted or fingerprint-blocked rooms refuse guest lookups without them |
| `CLIPSMITH_YT_CLIENT_ID` / `_SECRET` | *(empty)* | OAuth **Desktop app** client — empty means the YouTube buttons stay hidden |
| `CLIPSMITH_YT_PRIVACY` | `public` | `public` / `unlisted` / `private` for uploads |
| `CLIPSMITH_YT_CATEGORY` | `20` | YouTube category id (20 = Gaming, 24 = Entertainment) |
| `CLIPSMITH_TT_CLIENT_KEY` / `_SECRET` | *(empty)* | TikTok app credentials — empty means the TikTok buttons stay hidden |
| `CLIPSMITH_TT_PRIVACY` | `SELF_ONLY` | what to ask TikTok for; an unaudited app is forced to `SELF_ONLY` anyway |
| `CLIPSMITH_TT_MODE` | `draft` | `draft` drops it in your TikTok inbox (you post it publicly) · `direct` publishes, which an unaudited app can only do privately |
| `CLIPSMITH_IG_CLIENT_ID` / `_SECRET` | *(empty)* | Meta app credentials — empty means the Instagram buttons stay hidden |
| `CLIPSMITH_IG_USER_ID` | *(empty)* | only needed if the app can't use the direct upload |
| `CLIPSMITH_IG_UPLOAD` | `auto` | `auto` / `resumable` (direct bytes) / `url` (public link) |
| `CLIPSMITH_IG_PUBLIC_BASE` | *(empty)* | public HTTPS prefix your `work/` clips sit on (the `url` path) |
| `CLIPSMITH_IG_SHARE_FEED` | `1` | also show the Reel in the Feed tab |
| `CLIPSMITH_IG_AI_LABEL` | `0` | ask Instagram to label the clip as AI-generated |
| `CLIPSMITH_CRF` | `18` | x264 quality (lower = better; 18 ≈ visually lossless) |
| `CLIPSMITH_CPU_THREADS` | `0` | 0 = auto |

## Pipeline
```
source (file/URL) → transcribe (+ Twitch chat replay in parallel) → audio energy
→ scene cuts → style-aware candidate windows (+ chat-spike seeds) → LLM virality
scoring → editor re-cut pass → title/hook/hashtags → face-follow / region / split
reframe → captions + hook banner + chat overlay (ASS) → ffmpeg render (CRF 18)
→ clips + report
```

## Notes & limitations
- **Talking-head bias**: like all such tools, ranking is tuned for speech content;
  pure music / b-roll scores low. Use `--style gaming` (or the web dropdown) for
  gameplay VODs so hype/chat signals drive the ranking instead of hook vocabulary.
- **Trend** is timeless-appeal only (a local model has no live social feed).
- **Whisper size vs speed**: `small` ≈ 3–5× realtime on CPU; `medium` ≈ realtime;
  `large-v3` is slower but best for accents / non-English.
- **Face tracking** uses median filtering + velocity-clamped easing so the crop
  glides instead of snapping; it falls back to a static crop, then a center crop,
  if no reliable face is found. On **gaming** content, **Auto framing** first tries to
  locate the facecam PIP (a small, corner-hugging, stable-but-live face) and, when it
  finds one, renders the facecam-over-gameplay split instead of following a single face.
  If the auto-detector misses an unusual layout, switch the web picker to **Manual
  region** (box the gameplay) or **Facecam + gameplay** (box both) to take control.
- **Live auto-clip** records the stream you watch (stream copy into a rolling
  buffer) on your own bandwidth, and a spike is only queued once chat has been
  quiet for 6 s, so what you clip is a finished moment, not one still climbing.
  Clips render one at a time, so on a busy stream the queue can trail the live
  moment by a minute or two — the panel shows what is still going. Anonymous IRC
  is sampled by Twitch on very large channels, so there the spike is measured on a
  subset of chat.
- **Twitch chat signal** needs the VOD's chat to be available (public VOD, not
  sub-only). Any failure just disables the signal — the run still completes. The
  on-screen **chat overlay** rides the same replay and only appears when a clip
  actually contains a hot chat window.
- **Qwen3 thinking mode**: LM Studio builds that ignore the "disable thinking" flag
  are handled by giving the model a generous token budget and salvaging JSON from
  the reasoning field if needed.

## Troubleshooting
- **"Cannot reach LM Studio"** → open LM Studio, Developer tab → Start Server, load a model.
- **Empty transcript** → the video has no detectable speech.
- **Captions look tiny/huge** → edit `captions.py` `PlayResX/Y` + `Fontsize`.
- **Slow** → use `--whisper small` and the MoE model `qwen/qwen3.6-35b-a3b`.
