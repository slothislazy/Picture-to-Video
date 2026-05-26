# === Stdlib ===
import asyncio
import ast
import datetime
import io
import json
import logging
import os
import re
import time
import wave
import pickle
from dotenv import load_dotenv
from pathlib import Path
from typing import List, Tuple, Optional

# === Third-party ===
import requests
from PIL import Image as PILImage

# MoviePy v1 vs v2 compatibility
from moviepy import (
    VideoFileClip, ImageClip, TextClip, CompositeVideoClip,
    concatenate_videoclips, ColorClip, vfx, afx, AudioFileClip, CompositeAudioClip
)
from moviepy.video.tools.subtitles import SubtitlesClip

# Telegram
from telegram import Update
from telegram.ext import (
    Application, MessageHandler, ContextTypes, filters,
    ConversationHandler, CommandHandler
)

# Google GenAI
from google import genai
from google.genai import types

# YouTube
import googleapiclient.discovery
from googleapiclient.http import MediaFileUpload
from google_auth_oauthlib.flow import InstalledAppFlow

# === Logging ===
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
LOG = logging.getLogger("200gb")

# === Constants & Paths ===
ROOT = Path.cwd()
TMP  = ROOT / "_tmp"
SRC = ROOT / "_src"
TMP.mkdir(exist_ok=True)

# Defaults
DEFAULT_FPS = 30
DEFAULT_FONT = "Impact"  # Will map to impact.ttf on many systems; change if needed

# === Helpers ===
def pil_format_to_mime(fmt: str) -> str:
    mapping = {
        "PNG": "image/png", "JPEG": "image/jpeg", "JPG": "image/jpeg",
        "WEBP": "image/webp", "BMP": "image/bmp", "TIFF": "image/tiff", "GIF": "image/gif",
    }
    mime = mapping.get((fmt or "").upper())
    if not mime:
        raise ValueError(f"Unsupported image format: {fmt}")
    return mime


def safe_fps(clip: VideoFileClip) -> int:
    fps = getattr(clip, "fps", None)
    return int(fps) if fps else DEFAULT_FPS


def close_clip(c):
    try:
        if c:
            c.close()
    except Exception:
        pass


# === GenAI Client ===
def set_api_key(api_key: str) -> genai.Client:
    if not api_key:
        raise RuntimeError("Missing GOOGLE_GENAI_API_KEY env var.")
    return genai.Client(api_key=api_key)


def synthesize_tts(
    client: genai.Client,
    script_text: str,
    output_file: Path,
    voice_name: str = "Achernar",
    rate: int = 24000,
    channels: int = 1,
    sample_width: int = 2,
) -> Path:
    """
    Generate TTS WAV file using Gemini TTS.
    """
    resp = client.models.generate_content(
        model="gemini-2.5-flash-preview-tts",
        contents=("Be professional and make sure the overall time of the audio is 16 seconds. "
                  "Extract the text only and read it according to the timestamp. Read it at a moderate speed"
                  "Sound informational and professional: " + script_text),
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
                )
            ),
        )
    )

    audio_bytes = resp.candidates[0].content.parts[0].inline_data.data
    with wave.open(str(output_file), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(rate)
        wf.writeframes(audio_bytes)

    LOG.info("TTS saved to %s", output_file)
    return output_file


def generate_video_from_image(client: genai.Client, prompt: str):
    """
    Veo async operation block-until-done (as per your original logic).
    """
    op = client.models.generate_videos(
        model="veo-3.0-generate-001",
        prompt=prompt,
        config=types.GenerateVideosConfig(aspectRatio="9:16"),
    )
    LOG.info("Veo generation started: %s", op.name if hasattr(op, "name") else op)
    while not op.done:
        time.sleep(5)
        op = client.operations.get(op)
        LOG.info("Veo operation status: done=%s", op.done)

    return op.result.generated_videos


def generate_dual_prompts_and_script_with_gemini(client: genai.Client, image_path: Path):
    """
    Returns: title, description, prompt1, prompt2, script
    """
    with PILImage.open(image_path) as im:
        mime = pil_format_to_mime(im.format)
        buf = io.BytesIO()
        im.save(buf, format=im.format)
        img_bytes = buf.getvalue()

    system_prompt = (
        """
            You are a YouTube metadata assistant for 200gramsandbeyond. 
            Analyze the provided food image and return a JSON object with the following keys: 
            'title', 'description', 'prompt1', 'prompt2', and 'script'.

            TITLE: Write a compelling, SEO-optimized YouTube title (maximum 70 characters).

            DESCRIPTION: Write 2–4 sentences describing the dish’s texture, ingredients, and plating style. End with 3–5 relevant hashtags.

            PROMPT1: Write a 400-word Google Veo video prompt for an 8-second vertical ad segment focused on the preparation process. 
            Start with close-up cinematic shots of the raw ingredients used for cooking or baking. Then, show the process — such as cutting, mixing, or cooking. 
            DO NOT include or reference any real people, names, or likenesses. 
            DO NOT include any on-screen text, writing, numbers, words, or overlays. 
            Remove any mention of a chef’s name or personal identity. 

            PROMPT2: Write a 400-word Google Veo video prompt for an 8-second vertical ad segment focused on the plating, serving, or final reveal. 
            Use a cinematic dolly shot moving toward the wooden table or serving surface. 
            DO NOT include or reference any real people, names, or likenesses. 
            DO NOT include any on-screen text, writing, numbers, words, or overlays. 
            Remove any mention of a chef’s name or personal identity. 

            SCRIPT: Write a 16-second SRT-style subtitle script (from 00:00:00,000 to ~00:00:16,000). 
            The first line must begin with a short intro, followed by:
            - the dish name, 
            - the chef’s name, 
            - the class date (use numbers for the date, but spell out the month and day of the week), 
            - the class price (start with “for”, write the number in digits, and end with ‘IDR’), 
            - and end with a call-to-action (e.g., ‘More info in the description’ or ‘Join us’). 

            The script must:
            - Be written entirely in ALL CAPS.
            - Have timestamps spanning exactly 16 seconds total.
            - Be divided evenly into lines of 4–5 words each.
            - Follow this exact format:

            1
            00:00:00,280 --> 00:00:01,449
            THIS IS A TEST

            2
            00:00:01,449 --> 00:00:03,000
            THIS IS AN EXAMPLE

            Return ONLY valid JSON output, and ensure all values are properly quoted and escaped.
        """
    )

    resp = client.models.generate_content(
        model="gemini-2.5-pro",
        contents=[types.Content(
            role="user",
            parts=[types.Part(text=system_prompt),
                   types.Part(inline_data=types.Blob(mime_type=mime, data=img_bytes))]
        )],
    )

    text = (resp.text or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{"); end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            data = json.loads(text[start:end+1])
        else:
            data = {
                "title": "Untitled Video",
                "description": "Video generated from image.",
                "prompt1": "Create an 8-second cooking prep scene.",
                "prompt2": "Create an 8-second plating/final reveal scene.",
                "script": ""
            }

    return (
        data.get("title", "Untitled Video").strip(),
        data.get("description", "Video generated from image.").strip(),
        data.get("prompt1", "Create an 8-second cooking prep scene.").strip(),
        data.get("prompt2", "Create an 8-second plating/final reveal scene.").strip(),
        str(data.get("script", "")).strip(),
    )


# === SRT parsing ===
def _ts_to_seconds(ts: str) -> float:
    ts = ts.replace(",", ".")
    h, m, s = ts.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


_SRT_BLOCK_PAT = re.compile(
    r"\n?(\d+)\s*\n"
    r"(\d{2}:\d{2}:\d{2}[,\.]\d{1,3})\s*-->\s*"
    r"(\d{2}:\d{2}:\d{2}[,\.]\d{1,3})\s*\n"
    r"(.+?)(?=\n\s*\d+\s*\n|\Z)",
    flags=re.S
)

_TAGGED_ITEM_PAT = re.compile(
    r"""
    <index>\s*:\s*(\d+)\s*,\s*
    <line>\s*:\s*(\d{2}:\d{2}:\d{2}[,\.]\d{1,3})\s*-->\s*
                    (\d{2}:\d{2}:\d{2}[,\.]\d{1,3})\s*,\s*
    <text>\s*:\s*(.+?)
    (?=
      (?:\s*['"]\s*,\s*['"]\s*)?<index>\s*:  |
      \s*['"]?\s*\]\s*$                     |
      \s*$
    )
    """,
    flags=re.S | re.X
)


def _parse_time_range(line: str) -> Tuple[str, str]:
    m = re.fullmatch(
        r"\s*(\d{2}:\d{2}:\d{2}[,\.]\d{1,3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{1,3})\s*",
        line.strip()
    )
    if not m:
        raise ValueError(f"Bad time range: {line!r}")
    return m.group(1), m.group(2)


def parse_any_subs_str(text: str) -> List[Tuple[Tuple[float, float], str]]:
    """
    Returns list of ((start,end), caption) tuples.
    Supports plain SRT blocks, a tagged-item format, or a list of dicts.
    """
    out: List[Tuple[Tuple[float, float], str]] = []

    # Try Python literal first (list/dicts)
    try:
        obj = ast.literal_eval(text)
        # list of dicts
        if isinstance(obj, list) and obj and isinstance(obj[0], dict):
            for d in obj:
                line = str(d.get("line", "")).strip()
                start_ts, end_ts = _parse_time_range(line)
                caption = str(d.get("text") or d.get("narration") or "").strip()
                if caption:
                    start = _ts_to_seconds(start_ts.replace(".", ","))
                    end   = _ts_to_seconds(end_ts.replace(".", ","))
                    if end > start:
                        out.append(((start, end), caption))
            if out:
                return out

        # list of strings
        if isinstance(obj, list) and obj and isinstance(obj[0], str):
            for s in obj:
                m = _TAGGED_ITEM_PAT.search(s)
                if not m:
                    continue
                _, start_ts, end_ts, body = m.groups()
                caption = body.strip().strip('"').strip("'")
                caption = re.sub(r'\s*["\']?\s*\]\s*$', '', caption)
                caption = re.sub(r',\s*$', '', caption)
                if caption:
                    start = _ts_to_seconds(start_ts.replace(".", ","))
                    end   = _ts_to_seconds(end_ts.replace(".", ","))
                    if end > start:
                        out.append(((start, end), caption))
            if out:
                return out
    except Exception:
        pass

    # Plain SRT blocks
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for _idx, start_ts, end_ts, body in _SRT_BLOCK_PAT.findall(normalized):
        caption = body.strip()
        if caption:
            start = _ts_to_seconds(start_ts.replace(".", ","))
            end   = _ts_to_seconds(end_ts.replace(".", ","))
            if end > start:
                out.append(((start, end), caption))
    if out:
        return out

    # Tagged items as last resort
    for _idx, start_ts, end_ts, body in _TAGGED_ITEM_PAT.findall(text):
        caption = body.strip().strip('"').strip("'")
        caption = re.sub(r'\s*["\']?\s*\]\s*$', '', caption)
        caption = re.sub(r',\s*$', '', caption)
        if caption:
            start = _ts_to_seconds(start_ts.replace(".", ","))
            end   = _ts_to_seconds(end_ts.replace(".", ","))
            if end > start:
                out.append(((start, end), caption))

    return out


# === Video ops ===
def burn_subtitles_on_video(input_video: Path, srt_like_text: str, output_video: Path):
    """
    Bakes subtitles onto a video.
    """
    cues = parse_any_subs_str(srt_like_text)
    if not cues:
        raise ValueError("No subtitle cues parsed from script string.")

    video = VideoFileClip(str(input_video))
    W, H = video.size

    def make_textclip(txt):
        return TextClip(
            text=txt,
            font="_src/impact.ttf",
            font_size=58,
            color="white",
            stroke_color="black",
            stroke_width=3,
            method="caption",
            size=(int(W), int(H * 1.65)),
            text_align="center",
            interline=5,
        )

    subs = SubtitlesClip(cues, make_textclip=make_textclip)
    final = CompositeVideoClip([video, subs])
    final.write_videofile(
        str(output_video),
        codec="libx264",
        audio_codec="aac",
        fps=safe_fps(video),
        preset="medium",
        logger=None,
    )
    close_clip(final); close_clip(subs); close_clip(video)


def add_logo_intro(
    video_path: Path,
    logo_path: Path,
    output_path: Path,
    logo_seconds: float = 2.0,
    bg_color=(255, 255, 255),
    max_logo_width_ratio: float = 0.6,
    fade: float = 0.3,
    video_fade: float = 0.5
):
    """
    Adds a 2s logo card before the video.
    Uses set_* APIs for better cross-version compatibility.
    """
    video = VideoFileClip(str(video_path))
    W, H = video.w, video.h
    fps = safe_fps(video)

    bg = ColorClip(size=(W, H), color=bg_color).with_duration(logo_seconds).with_fps(fps)
    logo = ImageClip(str(logo_path)).with_duration(logo_seconds)
    if logo.w > int(W * max_logo_width_ratio):
        logo = logo.with_effects([vfx.Resize(width=int(W * max_logo_width_ratio))])

    logo_card = CompositeVideoClip([bg, logo.with_position("center")], size=(W, H)).with_duration(logo_seconds).with_fps(fps)

    if fade > 0:
        f = min(fade, logo_seconds / 2.0)
        logo_card = logo_card.with_effects([vfx.FadeIn(f)]).with_effects([vfx.FadeOut(f)])

    if video_fade > 0:
        video = video.with_effects([vfx.FadeIn(video_fade)])
        try:
            if video.audio:
                video = video.with_effects([vfx.FadeIn(video_fade)]).with_effects([afx.AudioFadeIn(video_fade)])
        except Exception:
            pass

    final = concatenate_videoclips([logo_card, video], method="compose")
    final.write_videofile(
        str(output_path),
        codec="libx264",
        audio_codec="aac",
        fps=fps,
        preset="medium",
        logger=None,
    )
    close_clip(final); close_clip(logo_card); close_clip(logo); close_clip(bg); close_clip(video)


def add_poster_intro(
    video_path: Path,
    poster_path: Path,
    output_path: Path,
    logo_seconds: float = 2.0,
    fade: float = 0.3,
    video_fade: float = 0.5
):
    """
    Overlays the poster on top of the existing video during the first
    `logo_seconds` without extending the clip length.
    """
    video = VideoFileClip(str(video_path))
    W, H = video.w, video.h
    fps = safe_fps(video)
    poster = ImageClip(str(poster_path)).with_duration(logo_seconds)
    poster = poster.with_effects([vfx.Resize(width=W)]).with_position("center").with_fps(fps)
    if fade > 0:
        f = min(fade, logo_seconds / 2.0)
        poster = poster.with_effects([vfx.FadeIn(f)]).with_effects([vfx.FadeOut(f)])
    if video_fade > 0:
        video = video.with_effects([vfx.FadeIn(video_fade)])
    final = CompositeVideoClip([video, poster], size=(W, H)).with_duration(video.duration).with_fps(fps)
    final.write_videofile(
        str(output_path),
        codec="libx264",
        audio_codec="aac",
        fps=fps,
        preset="medium",
        logger=None,
    )
    close_clip(final); close_clip(poster); close_clip(video)

def join_video_audio(
    video_path: Path,
    narration_wav: Path,
    output_path: Path,
    narration_delay: float = 2.0,
    narration_gain: float = 1.3,
    original_gain: float = 0.4,
) -> Path:
    """
    Mix original video audio with generated narration.
    If the narration exceeds 16 seconds, trim the leading delay so narration still
    aligns with the main 16s content (logo intro stays but no silent gap).
    """
    video = VideoFileClip(str(video_path))
    nar = AudioFileClip(str(narration_wav))
    try:
        effective_delay = narration_delay
        nar_duration = getattr(nar, "duration", None)
        if nar_duration:
            overflow = max(0.0, nar_duration - 16.0)
            if overflow > 0.0:
                # Remove overflow from the intro delay but do not go negative.
                effective_delay = max(0.0, narration_delay - overflow)

        delayed = nar.with_start(effective_delay)
        final_audio = CompositeAudioClip([delayed]).with_volume_scaled(narration_gain)
        orig_audio = video.audio.with_volume_scaled(original_gain)
        mixed = CompositeAudioClip([orig_audio, final_audio])
        final = video.with_audio(mixed)
        final.write_videofile(
            str(output_path),
            codec="libx264",
            audio_codec="aac",
            fps=safe_fps(video),
            threads=4,
            preset="medium",
            logger=None
        )
        close_clip(final); close_clip(mixed); close_clip(orig_audio)
    finally:
        close_clip(video); close_clip(nar)
    return output_path


# === YouTube Upload ===
def get_authenticated_service() -> googleapiclient.discovery.Resource:
    """
    Builds a YouTube client using OAuth InstalledAppFlow.
    Requires:
      - YT_CLIENT_SECRET_FILE (path to client_secret.json)
      - Token stored to token.pickle on first run
    """
    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    client_secret_file = os.getenv("YT_CLIENT_SECRET_FILE")
    if not client_secret_file:
        raise RuntimeError("Missing YT_CLIENT_SECRET_FILE env var.")

    creds = None
    token_path = ROOT / "token.pickle"
    if token_path.exists():
        with open(token_path, "rb") as f:
            creds = pickle.load(f)  # noqa: S301 (trusted local file)

    if not creds:
        flow = InstalledAppFlow.from_client_secrets_file(client_secret_file, scopes)
        creds = flow.run_local_server(port=0)
        with open(token_path, "wb") as f:
            pickle.dump(creds, f)

    return googleapiclient.discovery.build("youtube", "v3", credentials=creds)


def upload_video_youtube(file_path: Path, title: str, description: str, category: str = "22"):
    yt = get_authenticated_service()
    request = yt.videos().insert(
        part="snippet,status",
        body={
            "snippet": {"title": title, "description": description, "categoryId": category},
            "status": {"privacyStatus": "private"},
        },
        media_body=MediaFileUpload(str(file_path), chunksize=-1, resumable=True),
    )
    _ = request.execute()


# === TikTok Upload ===
def get_tiktok_access_token() -> str:
    client_key = os.getenv("TT_CLIENT_KEY")
    client_secret = os.getenv("TT_CLIENT_SECRET")
    refresh_token = os.getenv("TT_REFRESH_TOKEN")
    if not all([client_key, client_secret, refresh_token]):
        raise RuntimeError("Missing TikTok env vars (TT_CLIENT_KEY/TT_CLIENT_SECRET/TT_REFRESH_TOKEN).")

    url = "https://open.tiktokapis.com/v2/oauth/token/"
    data = {
        "client_key": client_key,
        "client_secret": client_secret,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    res = requests.post(url, data=data, timeout=30)
    res.raise_for_status()
    access_token = res.json().get("access_token")
    if not access_token:
        raise RuntimeError(f"TikTok token refresh failed: {res.text[:300]}")
    return access_token


def upload_video_tiktok(video_path: Path, title: str, description: str):
    access_token = get_tiktok_access_token()
    base = "https://open.tiktokapis.com"
    size = video_path.stat().st_size

    headers_json = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8"
    }
    init_body = {
        "post_info": {
            "title": f"{title}. {description}",
            "privacy_level": "SELF_ONLY",
            "disable_duet": False,
            "disable_comment": True,
            "disable_stitch": False,
            "video_cover_timestamp_ms": 10000,
        },
        "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size, "total_chunk_count": 1},
    }
    r = requests.post(f"{base}/v2/post/publish/video/init/", headers=headers_json, json=init_body, timeout=60)
    r.raise_for_status()
    data = r.json().get("data") or {}
    upload_url = data.get("upload_url")
    if not upload_url:
        raise RuntimeError(f"TikTok init failed: {r.text[:300]}")

    put_headers = {
        "Content-Type": "video/mp4",
        "Content-Length": str(size),
        "Content-Range": f"bytes 0-{size-1}/{size}",
    }
    with open(video_path, "rb") as f:
        put = requests.put(upload_url, data=f, headers=put_headers, timeout=300)
    put.raise_for_status()


# === Telegram Bot Handlers ===
async def handle_ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    sent_time = update.message.date
    reply_time = datetime.datetime.now(datetime.timezone.utc)
    latency = (reply_time - sent_time).total_seconds()
    await update.message.reply_text(f"Pong! 🏓\nReply time: {latency:.3f} seconds.")


async def handle_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Receives image, stores as photo_1.png, and starts pipeline.
    """
    if not (update.message and update.message.photo):
        return ConversationHandler.END

    photo = update.message.photo[-1]
    tg_file = await photo.get_file()
    save_path = TMP / "photo_1.png"
    await tg_file.download_to_drive(custom_path=str(save_path))
    context.user_data["save_path"] = str(save_path)

    await update.message.reply_text("✅ Image received. Generating video… ⏳")
    asyncio.create_task(run_pipeline(update, context))
    return ConversationHandler.END


async def handle_non_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await update.message.reply_text("❌ Please send an image/photo.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOG.exception("Exception while handling an update: %s", context.error)
    if update and isinstance(update, Update) and update.message:
        await update.message.reply_text("⚠️ An error occurred while processing your request. Please try again later.")


# === Core Pipeline ===
async def run_pipeline(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    1) Analyze image -> title/desc/prompt1/prompt2/script
    2) Generate two Veo segments
    3) Concatenate to 16s
    4) Burn subtitles
    5) Add poster + logo intros
    6) TTS + audio mix
    7) Upload to TikTok (YouTube optional)
    8) Send result back
    """
    save_path_str = context.user_data.get("save_path")
    if not save_path_str:
        await update.message.reply_text("❌ Missing image path. Please resend a photo.")
        return ConversationHandler.END

    image_path = Path(save_path_str)

    try:
        # === Clients / Secrets ===
        client = set_api_key(os.getenv("GOOGLE_GENAI_API_KEY"))

        # (1) Metadata + prompts + script
        yt_title, yt_description, prompt1, prompt2, script = generate_dual_prompts_and_script_with_gemini(client, image_path)


        # (2) Veo generations
        vids1 = generate_video_from_image(client, prompt1)
        vids2 = generate_video_from_image(client, prompt2)
        await update.message.reply_text("⏳ Video generated, editing video...")

        if not vids1:
            await update.message.reply_text("⚠️ First segment: no videos were generated.")
            return ConversationHandler.END
        if not vids2:
            await update.message.reply_text("⚠️ Second segment: no videos were generated.")
            return ConversationHandler.END

        # (3) Download results
        seg1_raw = TMP / "seg1_raw.mp4"
        client.files.download(file=vids1[0].video)
        vids1[0].video.save(str(seg1_raw))

        seg2_raw = TMP / "seg2_raw.mp4"
        client.files.download(file=vids2[0].video)
        vids2[0].video.save(str(seg2_raw))

        # (4) Concatenate
        concat_path = TMP / "combined_16s.mp4"
        c1 = VideoFileClip(str(seg1_raw))
        c2 = VideoFileClip(str(seg2_raw))
        try:
            fps = safe_fps(c1) or safe_fps(c2)
            joined = concatenate_videoclips([c1, c2], method="compose")
            joined.write_videofile(
                str(concat_path),
                codec="libx264",
                audio_codec="aac",
                fps=fps,
                preset="medium",
                logger=None,
            )
        finally:
            close_clip(c1); close_clip(c2); close_clip(joined if 'joined' in locals() else None)
        
        await update.message.reply_text("⏳ Generating subtitles...")

        # (5) Burn subtitles
        subbed_path = TMP / "subbed.mp4"
        try:
            burn_subtitles_on_video(concat_path, script, subbed_path)
        except Exception as e:
            LOG.warning("Sub burn failed; using concat video. Error: %s", e)
            subbed_path = concat_path

        # (6) Intros
        with_logo_poster = TMP / "with_logo_poster.mp4"
        with_logo_all    = TMP / "with_logo_all.mp4"

        poster_path = TMP / "photo_1.png"         # Adjust if your poster is elsewhere
        logo_path   = SRC / "200gb_no_bg.png"     # Adjust to your logo asset

        add_poster_intro(subbed_path, poster_path, output_path=with_logo_poster)
        add_logo_intro(with_logo_poster, logo_path, output_path=with_logo_all)

        # (7) TTS + audio mix
        wav_path = TMP / "narration.wav"
        synthesize_tts(client, script, wav_path)
        final_mp4 = ROOT / "final_with_audio.mp4"
        join_video_audio(with_logo_all, wav_path, final_mp4)

        # (8) Uploads
        try:
            upload_video_youtube(final_mp4, yt_title, yt_description)
            await update.message.reply_text("✅ YouTube upload successful!")
        except Exception as e:
            await update.message.reply_text(f"⚠️ YouTube upload failed: {e}")

        try:
            upload_video_tiktok(final_mp4, yt_title, yt_description)
            await update.message.reply_text("✅ TikTok upload successful!")
        except Exception as e:
            await update.message.reply_text(f"⚠️ TikTok upload failed: {e}")

        # Send back to user
        with open(final_mp4, "rb") as vid:
            await update.message.reply_video(vid, caption="Video finished editing! 🎉")

        await update.message.reply_text("✅ Done!")
        return ConversationHandler.END

    except Exception as e:
        LOG.exception("Pipeline error")
        if update and update.message:
            await update.message.reply_text(f"⚠️ Pipeline error: `{e}`", parse_mode="Markdown")
        return ConversationHandler.END


# === App bootstrap ===
def main():
    """
    Required env vars:
      TELEGRAM_BOT_TOKEN
      GOOGLE_GENAI_API_KEY
      # TikTok:
      TT_CLIENT_KEY, TT_CLIENT_SECRET, TT_REFRESH_TOKEN
      # YouTube (optional):
      YT_CLIENT_SECRET_FILE  -> path to client_secret.json
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN env var.")

    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("ping", handle_ping))
    app.add_handler(MessageHandler(filters.PHOTO, handle_image))
    app.add_handler(MessageHandler(~(filters.PHOTO | filters.COMMAND), handle_non_image))
    app.add_error_handler(error_handler)

    app.run_polling(close_loop=False)

if __name__ == "__main__":
    
    load_dotenv()
    main()
