# Picture-to-Video

A Telegram-based AI bot that turns a single food image into a fully edited 16-second vertical promo video, then publishes it to YouTube and TikTok — all from one photo upload in chat.

Built around **Google Gemini 2.5 Pro** (metadata + scripting), **Google Veo 3** (video generation), **Gemini TTS** (narration), and **MoviePy** (post-production).

---

## What it does

Send the bot a food photo. It will:

1. **Analyze the image** with Gemini 2.5 Pro and return a structured JSON containing:
   - SEO-optimized YouTube title
   - 2–4 sentence description with hashtags
   - Two cinematic 400-word Veo video prompts (one for preparation, one for plating/reveal)
   - A timestamped 16-second SRT subtitle script
2. **Generate two 8-second vertical (9:16) clips** with Google Veo 3.
3. **Concatenate** them into a single 16-second video.
4. **Burn subtitles** onto the video using the generated SRT script (Impact font, white text with black stroke).
5. **Add intros**:
   - Poster overlay (the original uploaded image) during the first 2 seconds
   - 2-second animated logo card with fade-in/out
6. **Generate narration** with Gemini TTS (voice: `Achernar`) and mix it with the original audio (narration gain 1.3, ambience gain 0.4, 2-second delay to align with main content).
7. **Upload** the final MP4 to YouTube (private) and TikTok (self-only) via OAuth.
8. **Send the finished video back** to the user in the same Telegram chat.

A companion `notificationBot.py` provides Google Sheets + Drive integration for an online class management workflow (registration tracking, scheduled notifications).

---

## Architecture

```
Telegram photo
      |
      v
[ Gemini 2.5 Pro ] --> title, description, prompt1, prompt2, SRT script
      |
      +--> [ Veo 3 ] x2 --> seg1.mp4 + seg2.mp4
      |          |
      |          v
      |   concatenate (16s)
      |          |
      |          v
      |   burn subtitles  (MoviePy + SubtitlesClip)
      |          |
      |          v
      |   add poster intro + logo intro
      |          |
      |          v
      +--> [ Gemini TTS ] --> narration.wav
                   |
                   v
            mix audio + video --> final_with_audio.mp4
                   |
                   +--> YouTube upload (OAuth)
                   +--> TikTok upload (refresh-token OAuth)
                   +--> Reply back to Telegram user
```

---

## Project structure

```
Picture to Video/
├── clean_main.py            # Main Telegram bot + full video pipeline
├── notificationBot.py       # Class registration / Drive integration bot
├── final_with_audio.mp4     # Last rendered output
├── token.pickle             # Cached YouTube OAuth credentials
├── _src/
│   ├── 200gb_no_bg.png      # Logo asset used for intro card
│   ├── impact.ttf           # Subtitle font
│   └── client_secret_*.json # YouTube OAuth client secret
└── _tmp/                    # Working directory for intermediate files
    ├── photo_1.png          # Downloaded user photo
    ├── seg1_raw.mp4         # Veo segment 1
    ├── seg2_raw.mp4         # Veo segment 2
    ├── combined_16s.mp4
    ├── subbed.mp4
    ├── with_logo_poster.mp4
    ├── with_logo_all.mp4
    └── narration.wav
```

---

## Requirements

- Python 3.10+
- A Google AI Studio API key with access to Gemini 2.5 Pro, Veo 3, and Gemini TTS
- A Telegram bot token (via [@BotFather](https://t.me/BotFather))
- A Google Cloud OAuth client (for YouTube uploads)
- A TikTok developer app with `video.publish` scope

### Python dependencies

```bash
pip install python-telegram-bot[ext] \
            google-genai \
            google-api-python-client google-auth-oauthlib \
            moviepy pillow requests python-dotenv \
            gspread oauth2client
```

> **Note:** `moviepy` v2 is required (the code uses the `with_effects`, `with_duration`, `with_position` chained API).

---

## Environment variables

Create a `.env` file in the project root:

```env
# Telegram
TELEGRAM_BOT_TOKEN=123456:ABC-...

# Google GenAI (Gemini + Veo + TTS)
GOOGLE_GENAI_API_KEY=AIzaSy...

# YouTube upload (OAuth installed-app flow)
YT_CLIENT_SECRET_FILE=_src/client_secret_xxx.json

# TikTok
TT_CLIENT_KEY=awxxxxxxxxxxxx
TT_CLIENT_SECRET=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TT_REFRESH_TOKEN=rft.xxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

On the first YouTube upload, a browser window opens for OAuth consent and the resulting token is cached to `token.pickle`.

---

## Running the bot

```bash
python clean_main.py
```

The bot polls Telegram and listens for:
- `/ping` — replies with round-trip latency
- Any photo message — triggers the full pipeline
- Any non-photo message — replies asking for an image

While the pipeline runs (typically a few minutes, bottlenecked by Veo generation), the bot sends progress messages back to the user (`Video generated, editing video...`, `Generating subtitles...`, `YouTube upload successful!`, etc.).

---

## Key implementation details

- **Structured Gemini output.** The image-to-metadata call requests a strict JSON schema (`title`, `description`, `prompt1`, `prompt2`, `script`). A fallback parser extracts the JSON object even if Gemini wraps it in prose.
- **SRT parser supports three formats.** Plain SRT blocks, Python literal lists of dicts, and a custom tagged `<index>:..,<line>:..,<text>:..` format — useful because Gemini occasionally returns the script in one of these alternate shapes.
- **Audio overflow handling.** When generated narration exceeds 16 seconds, the leading delay (used to wait for the logo card) is trimmed so the voice still aligns with the main content rather than spilling past the end.
- **MoviePy v2 API.** All clip transforms use the chained `with_*` / `with_effects([vfx.X])` API for forward compatibility.
- **Async pipeline.** `run_pipeline` is launched via `asyncio.create_task` so the bot stays responsive during the multi-minute generation.
- **Resumable uploads.** YouTube uses `MediaFileUpload(..., resumable=True)`; TikTok uses the chunked init/PUT flow with `FILE_UPLOAD` source.

---

## Customization

| What | Where |
| --- | --- |
| Voice | `synthesize_tts(..., voice_name="Achernar")` in `clean_main.py` |
| Subtitle font / size / color | `make_textclip` inside `burn_subtitles_on_video` |
| Logo image | `_src/200gb_no_bg.png` (or change `logo_path` in `run_pipeline`) |
| Intro duration | `logo_seconds` parameter on `add_logo_intro` / `add_poster_intro` |
| Narration mix levels | `narration_gain` / `original_gain` on `join_video_audio` |
| Veo aspect ratio | `GenerateVideosConfig(aspectRatio="9:16")` in `generate_video_from_image` |
| YouTube privacy | `"privacyStatus": "private"` in `upload_video_youtube` |
| TikTok privacy | `"privacy_level": "SELF_ONLY"` in `upload_video_tiktok` |

---

## Known limitations

- Veo generation is slow and counts against your quota — each photo costs two 8-second generations.
- The bot processes one image at a time per chat; concurrent uploads in the same conversation may interleave temp files in `_tmp/`.
- TikTok uploads require an approved developer app and a manually obtained long-lived refresh token.
- Subtitle rendering depends on `_src/impact.ttf` being present (the code references it by relative path).

---
