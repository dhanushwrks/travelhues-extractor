"""Fetch a public Instagram reel or YouTube video with yt-dlp.

Downloads audio as 16 kHz mono wav (ffmpeg), and returns the post caption,
metadata, and thumbnail URL. No login, cookies, or proxies are used. Temp
audio is the caller's responsibility: ``download_audio`` writes into ``workdir``
and the pipeline deletes that directory.

A missing audio track is ``NoSpeech`` (the pipeline then keeps the caption).
Other yt-dlp failures are classified the same way as the prototype.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from travelhues_extractor.errors import (
    BlockedOrLoginRequired,
    DownloadFailed,
    NoSpeech,
    NotFound,
    PipelineError,
    RateLimited,
    UnsupportedURL,
)

_IG = re.compile(r"instagram\.com/(reel|reels|p)/([A-Za-z0-9_-]+)", re.I)
_YT = re.compile(
    r"(?:youtube\.com/(?:watch\?.*v=|shorts/|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})",
    re.I,
)
_TT = re.compile(r"tiktok\.com/(?:@[^/]+/video/|t/)?([0-9]+)", re.I)
_HASHTAG = re.compile(r"#([\w]+)", re.UNICODE)
_MENTION = re.compile(r"@([A-Za-z0-9._]+)")


@dataclass
class Media:
    """Metadata plus a local audio path. Thumbnail bytes are best-effort."""

    url: str
    canonical_url: str
    platform: str
    external_id: str | None = None
    title: str | None = None
    caption: str | None = None
    author_handle: str | None = None
    author_name: str | None = None
    author_url: str | None = None
    duration_s: float | None = None
    thumbnail_url: str | None = None
    thumbnail_expires_at: str | None = None
    audio_path: str = ""
    posted_at: str | None = None
    location_tag: str | None = None
    hashtags: list[str] = field(default_factory=list)
    mentioned_accounts: list[str] = field(default_factory=list)


def parse_url(url: str) -> dict:
    """Platform, external id, and a canonical URL with tracking params removed.

    YouTube watch / shorts / youtu.be links for the same video share one
    canonical ``watch?v=`` URL so later cache keys do not fragment.
    """
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise UnsupportedURL(f"not a public http(s) video url: {raw[:180]}")
    ig = _IG.search(raw)
    if ig:
        kind = "reel" if ig.group(1).lower() == "reels" else ig.group(1).lower()
        shortcode = ig.group(2)
        return {
            "platform": "instagram",
            "external_id": shortcode,
            "canonical_url": f"https://www.instagram.com/{kind}/{shortcode}/",
        }
    yt = _YT.search(raw)
    if yt:
        video_id = yt.group(1)
        return {
            "platform": "youtube",
            "external_id": video_id,
            "canonical_url": f"https://www.youtube.com/watch?v={video_id}",
        }
    tt = _TT.search(raw)
    if tt and "tiktok.com" in parsed.netloc.lower():
        return {
            "platform": "tiktok",
            "external_id": tt.group(1),
            "canonical_url": f"{parsed.scheme}://{parsed.netloc}{parsed.path}",
        }
    return {
        "platform": "other",
        "external_id": None,
        "canonical_url": f"{parsed.scheme}://{parsed.netloc}{parsed.path}",
    }


def thumbnail_expires_at(url: str | None) -> str | None:
    """Decode an Instagram CDN ``oe`` hex expiry into an UTC ISO timestamp.

    ``oe`` is the unix time the signed thumbnail URL stops working. Other
    hosts return None.
    """
    if not url:
        return None
    oe = (parse_qs(urlparse(url).query).get("oe") or [None])[0]
    if not oe or not re.fullmatch(r"[0-9A-Fa-f]{6,16}", oe):
        return None
    try:
        stamp = int(oe, 16)
    except ValueError:
        return None
    if stamp < 1_000_000_000 or stamp > 4_000_000_000:
        return None
    return datetime.fromtimestamp(stamp, UTC).isoformat().replace("+00:00", "Z")


def caption_tags(caption: str | None) -> tuple[list[str], list[str]]:
    if not caption:
        return [], []
    hashtags: list[str] = []
    mentions: list[str] = []
    for tag in _HASHTAG.findall(caption):
        if tag not in hashtags:
            hashtags.append(tag)
    for handle in _MENTION.findall(caption):
        if handle not in mentions:
            mentions.append(handle)
    return hashtags, mentions


def classify_ytdlp_error(message: str) -> PipelineError:
    """Map a yt-dlp error string onto a pipeline error. Same rules as the prototype."""
    lowered = message.lower()
    if "unsupported url" in lowered:
        return UnsupportedURL(message)
    if any(token in lowered for token in ("audio codec", "no audio", "does not contain any stream")):
        return NoSpeech("video has no audio track: " + message)
    if any(token in lowered for token in ("429", "too many requests", "rate-limit", "rate limit")):
        return RateLimited(message)
    if any(
        token in lowered
        for token in (
            "login required",
            "log in",
            "login",
            "cookies",
            "sign in",
            "confirm you",
            "not a bot",
            "403",
            "forbidden",
            "restricted video",
            "private",
            "empty media response",
            "authentication",
        )
    ):
        return BlockedOrLoginRequired(message)
    if any(
        token in lowered
        for token in (
            "404",
            "not found",
            "unavailable",
            "removed",
            "does not exist",
            "no video formats",
            "there is no video in this post",
        )
    ):
        return NotFound(message)
    return DownloadFailed(message)


def _posted_at(info: dict) -> str | None:
    stamp = info.get("timestamp") or info.get("release_timestamp")
    if isinstance(stamp, (int, float)) and stamp > 0:
        return datetime.fromtimestamp(stamp, UTC).isoformat().replace("+00:00", "Z")
    upload = info.get("upload_date")
    if isinstance(upload, str) and re.fullmatch(r"\d{8}", upload):
        return f"{upload[:4]}-{upload[4:6]}-{upload[6:8]}T00:00:00Z"
    return None


def _location_tag(info: dict) -> str | None:
    location = info.get("location")
    if isinstance(location, str) and location.strip():
        return location.strip()
    if isinstance(location, dict):
        name = location.get("name") or location.get("description")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def _save_thumbnail(url: str | None, workdir: str) -> None:
    """Best-effort thumbnail download. Failure leaves the remote URL in place."""
    if not url:
        return
    dest = os.path.join(workdir, "thumbnail.jpg")
    try:
        request = Request(url, headers={"User-Agent": "travelhues-extractor/0.1"})
        with urlopen(request, timeout=15) as response:  # noqa: S310 - thumbnail URL from yt-dlp
            data = response.read(2_000_000)
        if data:
            with open(dest, "wb") as handle:
                handle.write(data)
    except Exception:
        return


def _ydl_options(workdir: str, *, download: bool, sleep_opts: bool) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "retries": 3,
        "extractor_retries": 2,
        "fragment_retries": 3,
        "socket_timeout": 20,
        # Never attach an account. Public media only.
        "cookiefile": None,
    }
    if download:
        opts.update(
            {
                "format": "bestaudio/best",
                "outtmpl": os.path.join(workdir, "audio.%(ext)s"),
                "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav"}],
                "postprocessor_args": {"extractaudio": ["-ar", "16000", "-ac", "1"]},
            }
        )
    if sleep_opts:
        opts.update({"sleep_interval_requests": 1, "sleep_interval": 1, "max_sleep_interval": 3})
    return opts


def _extract(url: str, workdir: str, *, download: bool, sleep_opts: bool) -> dict:
    import yt_dlp

    opts = _ydl_options(workdir, download=download, sleep_opts=sleep_opts)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=download)
    except yt_dlp.utils.DownloadError as exc:
        raise classify_ytdlp_error(str(exc)) from exc
    if isinstance(info, dict) and info.get("entries"):
        info = next((entry for entry in info["entries"] if entry), info)
    return info or {}


def download_audio(url: str, workdir: str, sleep_opts: bool = True) -> dict:
    """Download audio only as wav 16 kHz mono. Prototype-compatible return dict.

    Also used by ``bench/dl_batch.py``. Raises ``PipelineError`` subclasses;
    does not catch them.
    """
    info = _extract(url, workdir, download=True, sleep_opts=sleep_opts)
    wav = os.path.join(workdir, "audio.wav")
    if not os.path.exists(wav):
        raise DownloadFailed("audio.wav not produced")
    return {
        "path": wav,
        "title": info.get("title"),
        "uploader": info.get("uploader"),
        "description": info.get("description") or "",
        "duration": info.get("duration"),
        "info": info,
    }


def fetch_reel(url: str, workdir: str, *, sleep_opts: bool = True) -> Media:
    """Download audio (when present) and return caption, metadata, and thumbnail.

    ``NoSpeech`` carries ``.meta`` set to a ``Media`` without audio when yt-dlp
    still returned a description, so the pipeline can fall back to the caption.
    """
    identity = parse_url(url)
    try:
        fetched = download_audio(url, workdir, sleep_opts=sleep_opts)
        info = fetched["info"]
        audio_path = fetched["path"]
    except NoSpeech as exc:
        try:
            info = _extract(url, workdir, download=False, sleep_opts=False)
        except PipelineError:
            raise exc from None
        media = _media_from_info(url, identity, info, audio_path="")
        raise NoSpeech(str(exc), meta=media, details=exc.details) from exc
    _save_thumbnail(info.get("thumbnail"), workdir)
    return _media_from_info(url, identity, info, audio_path=audio_path)


def _media_from_info(url: str, identity: dict, info: dict, *, audio_path: str) -> Media:
    caption = info.get("description") or ""
    caption = caption if caption.strip() else None
    hashtags, mentions = caption_tags(caption)
    thumb = info.get("thumbnail")
    if not isinstance(thumb, str):
        thumb = None
    duration = info.get("duration")
    duration_s = float(duration) if isinstance(duration, (int, float)) else None
    return Media(
        url=url,
        canonical_url=identity["canonical_url"],
        platform=identity["platform"],
        external_id=identity.get("external_id") or info.get("id"),
        title=info.get("title"),
        caption=caption,
        author_handle=info.get("uploader_id") or info.get("channel_id"),
        author_name=info.get("uploader") or info.get("channel"),
        author_url=info.get("uploader_url") or info.get("channel_url"),
        duration_s=duration_s,
        thumbnail_url=thumb,
        thumbnail_expires_at=thumbnail_expires_at(thumb),
        audio_path=audio_path,
        posted_at=_posted_at(info),
        location_tag=_location_tag(info),
        hashtags=hashtags,
        mentioned_accounts=mentions,
    )
