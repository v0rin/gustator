"""Timed text, bounded local audio conversion and public video metadata."""

import html
import logging
import math
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from tempfile import TemporaryFile
from typing import BinaryIO, Literal
from urllib.parse import parse_qs, urlsplit

import httpx
import pysubs2
from yt_dlp import YoutubeDL
from yt_dlp.extractor.twitter import TwitterIE
from yt_dlp.extractor.youtube import YoutubeIE
from yt_dlp.networking import Request, Response
from yt_dlp.networking.exceptions import RequestError

from ..domain import GustatorError, Origin, Segment, Source
from ..settings import Settings
from ..timing import SAMPLE_RATE, speech_start, timestamp

type Platform = Literal["X", "YouTube"]
type Fetch = Callable[[str], tuple[bytes, str, str]]
type Media = Callable[[bytes, str], tuple[list[Segment], float | None, list[str]]]

VOICE = re.compile(r"<v(?:\.[^\s>]*)?\s+([^<>]+)>|</v>", re.I)
LABEL = re.compile(r"^>>\s*([^:<>]+):\s+")
WORD_TIME = re.compile(r"<(?:\d+:)?\d\d:\d\d\.\d+>")
ROLLING_WORDS = 100
ROLLING_GAP_MS = 250
# A gap may be silence; it is not proof that the words on either side are continuous.
MAX_UNEXPLAINED_SECONDS = 30
MAX_UNEXPLAINED_FRACTION = 0.05
TIMING_TOLERANCE_SECONDS = 3
TRANSCRIBE_GAP_FRACTION = 0.10
CAPTION_GAP = "Timed text has a gap or an unverified ending. Check the original for missing speech."
CAPTION_ERROR = "No readable timed captions. Supply a UTF-8 SRT or WebVTT file."
MEDIA_ERROR = "Could not read the audio. Check FFmpeg and supply a playable audio or video file."
TOO_LONG = "Media exceeds the configured duration limit. Supply a shorter clip."
NO_VIDEO = "No accessible public clip found. Upload the media or a timed transcript."
SPEAKERS = "Speaker labels may be missing or unreliable."

# Only the seekable input descriptor is available, never a filesystem or network protocol.
DEMUXERS = "wav,mp3,aac,flac,ogg,aiff,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts"
INPUT = ["-protocol_whitelist", "fd", "-format_whitelist", DEMUXERS, "-i", "fd:"]
PCM_BYTES_PER_SECOND = SAMPLE_RATE * 2  # mono signed 16-bit samples
MP3_BITRATE = 48000
MP3_OVERHEAD = 1024  # encoder padding, frame rounding and header
PROBE = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", *INPUT]
FFMPEG = ["ffmpeg", "-nostdin", "-v", "error"]
RESAMPLE = ["-ac", "1", "-af", f"aresample={SAMPLE_RATE}:async=1:first_pts=0"]
PCM = ["-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "pipe:0"]
MP3 = ["-c:a", "libmp3lame", "-b:a", str(MP3_BITRATE), "-f", "mp3", "pipe:1"]
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtubei.googleapis.com"}
X_HOSTS = {"cdn.syndication.twimg.com", "video.twimg.com"}
EXTRACTOR_LOG = logging.Logger("public-video", level=logging.CRITICAL + 1)


def _voices(raw: str, origin: Origin):
    parts = VOICE.split(raw)
    for i in range(0, len(parts), 2):
        speaker = html.unescape(parts[i - 1]).strip() if i and parts[i - 1] else None
        text = re.sub(r"<[^<>]*>|\{\\[^{}]*\}", "", parts[i])
        text = " ".join(html.unescape(text).split())
        # An ordinary colon (e.g. "Note:") is not a speaker declaration.
        if not speaker and origin != "auto-caption" and (match := LABEL.match(text)):
            speaker, text = match[1], text[match.end() :]
        if text:
            yield speaker or None, text.split()


@dataclass(frozen=True)
class CaptionTrack:
    segments: list[Segment]
    gap: bool
    missing_seconds: float


def caption_track(data: bytes, origin: Origin, duration: float | None) -> CaptionTrack:
    try:
        text = data.decode("utf-8-sig").strip().replace("\r\n", "\n")
        fmt = "vtt" if text.startswith("WEBVTT") else "srt"
        if fmt == "vtt":
            # Keep only timing lines and their cue bodies, not notes, styles or cue IDs.
            blocks = []
            for block in re.split(r"\n[ \t]*\n", text):
                first, _, rest = block.partition("\n")
                if not first.startswith(("NOTE", "STYLE", "REGION")) and "-->" in block:
                    blocks.append(block if "-->" in first else rest)
            text = "\n\n".join(blocks)
        # Two inline word timestamps can otherwise look like a new cue to pysubs2.
        rolling = origin == "auto-caption" or WORD_TIME.search(text) is not None
        cues = pysubs2.SSAFile.from_string(
            WORD_TIME.sub("", text), format_=fmt, keep_html_tags=True
        )
    except ValueError:
        raise GustatorError(CAPTION_ERROR) from None

    result = []
    previous, last_speaker, end = [], None, 0
    covered_until = 0.0
    tolerance = MAX_UNEXPLAINED_SECONDS
    if duration is not None:
        tolerance = min(
            tolerance, max(TIMING_TOLERANCE_SECONDS, duration * MAX_UNEXPLAINED_FRACTION)
        )
    invalid_cues = False
    missing = 0.0
    for cue in cues:
        if cue.end <= cue.start:
            invalid_cues = True
            continue
        start = cue.start / 1000
        for speaker, words in _voices(cue.plaintext, origin):
            if start - covered_until > tolerance:
                missing += start - covered_until
            covered_until = max(covered_until, cue.end / 1000)
            overlap = 0
            if rolling and speaker == last_speaker and cue.start <= end + ROLLING_GAP_MS:
                for size in range(min(len(previous), len(words), ROLLING_WORDS), 0, -1):
                    if previous[-size:] == words[:size]:
                        overlap = size
                        break
            previous, last_speaker, end = words, speaker, cue.end
            if overlap < len(words):
                result.append(
                    Segment(
                        text=" ".join(words[overlap:]),
                        origin=origin,
                        speaker=speaker,
                        start=start,
                        location=timestamp(start),
                    )
                )
    if not result:
        raise GustatorError(CAPTION_ERROR)
    if duration is not None and abs(duration - covered_until) > tolerance:
        if covered_until > duration:
            invalid_cues = True
        else:
            missing += duration - covered_until
    return CaptionTrack(result, invalid_cues or missing > 0, missing)


def _decode(data: bytes, pcm: BinaryIO, settings: Settings) -> float:
    with TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        probe = subprocess.run(
            PROBE,
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=settings.timeout_seconds,
            check=True,
        ).stdout.strip()
        duration = float(probe) if probe and probe != b"N/A" else 0.0
        if not math.isfinite(duration) or duration > settings.max_media_seconds:
            raise GustatorError(TOO_LONG)
        # Never trust container duration alone. Decode one bounded stream, then cut on
        # sample boundaries so MP3 padding does not accumulate between billed chunks.
        source.seek(0)
        limit = settings.max_media_seconds + 1
        bounds = ["-t", str(limit), "-fs", str(limit * PCM_BYTES_PER_SECOND)]
        decode = [*FFMPEG, *INPUT, "-map", "0:a:0", *RESAMPLE, *bounds, "-f", "s16le", "pipe:1"]
        subprocess.run(
            decode,
            stdin=source,
            stdout=pcm,
            stderr=subprocess.DEVNULL,
            timeout=settings.timeout_seconds,
            check=True,
        )
    decoded = pcm.tell() / PCM_BYTES_PER_SECOND
    if decoded > settings.max_media_seconds:
        raise GustatorError(TOO_LONG)
    if not decoded:
        raise GustatorError(MEDIA_ERROR)
    pcm.seek(0)
    return max(duration, decoded)


def process_audio(
    data: bytes, name: str, settings: Settings, transcribe: Callable[[bytes, float], list[Segment]]
) -> tuple[list[Segment], float, list[str]]:
    # The supplied name is untrusted and deliberately never passed to FFmpeg.
    if len(data) > settings.max_download_bytes:
        raise GustatorError("Media exceeds the configured download limit. Upload a smaller file.")
    fits = (settings.max_audio_chunk_bytes - MP3_OVERHEAD) * 8 // MP3_BITRATE
    seconds = min(settings.audio_chunk_seconds, fits)
    if seconds < 1:
        raise GustatorError("Increase the configured audio chunk byte limit.")
    segments = []
    try:
        with TemporaryFile() as pcm:
            duration = _decode(data, pcm, settings)
            offset = 0.0
            while chunk := pcm.read(seconds * PCM_BYTES_PER_SECOND):
                audio = subprocess.run(
                    [*FFMPEG, *PCM, *MP3],
                    input=chunk,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=settings.timeout_seconds,
                    check=True,
                ).stdout
                if not audio or len(audio) > settings.max_audio_chunk_bytes:
                    raise GustatorError("Cannot fit the audio. Reduce the audio chunk duration.")
                length = len(chunk) / PCM_BYTES_PER_SECOND
                for segment in transcribe(audio, length):
                    start = offset + speech_start(segment.start, length)
                    segments.append(
                        segment.model_copy(update={"start": start, "location": timestamp(start)})
                    )
                offset += length
    except (OSError, ValueError, subprocess.SubprocessError):
        raise GustatorError(MEDIA_ERROR) from None
    if not segments:
        raise GustatorError("No speech detected. Supply a timed transcript.")
    return segments, duration, ["Audio only; visuals were not analyzed.", SPEAKERS]


class _AttachedClipIE(TwitterIE):
    def _extract_status(self, twid):
        # TwitterIE normally merges quoted media, follows cards and can use a guest
        # session. Take only the public syndication response's own attachments.
        status = self._call_syndication_api(twid)
        return {
            "possibly_sensitive": status.get("possibly_sensitive"),
            "extended_entities": {"media": status.get("mediaDetails") or []},
        }


class _PublicDL(YoutubeDL):
    """Keep even extractor-internal metadata requests on the selected public platform."""

    def urlopen(self, req: Request) -> Response:
        url = urlsplit(req.url)
        if url.scheme != "https" or url.netloc not in self.params["metadata_hosts"]:
            raise RequestError("Unsupported metadata host")
        # No redirects, cookies, login headers or crawler impersonation.
        headers = {
            k: v
            for k, v in req.headers.items()
            if k.lower() not in {"authorization", "cookie", "user-agent"}
        }
        try:
            with httpx.stream(
                req.method,
                req.url,
                headers=headers,
                content=req.data,
                follow_redirects=False,
                trust_env=False,
                timeout=self.params["socket_timeout"],
            ) as response:
                response.raise_for_status()
                body = BytesIO()
                for chunk in response.iter_bytes():
                    body.write(chunk)
                    if body.tell() > self.params["max_filesize"]:
                        raise RequestError("Metadata exceeds the download limit")
                body.seek(0)
                return Response(body, req.url, response.headers, response.status_code)
        except httpx.HTTPError:
            raise RequestError("Could not retrieve public metadata") from None


def _metadata(url: str, kind: Platform, settings: Settings) -> dict:
    options = {
        "quiet": True,
        "logger": EXTRACTOR_LOG,
        "no_warnings": True,
        "noplaylist": True,
        "geo_bypass": False,
        "cachedir": False,
        "extractor_retries": 0,
        "skip_download": True,
        "ignore_no_formats_error": True,
        "socket_timeout": settings.timeout_seconds,
        "max_filesize": settings.max_download_bytes,
        "metadata_hosts": YOUTUBE_HOSTS if kind == "YouTube" else X_HOSTS,
        "extractor_args": {"youtube": {"skip": ["hls", "dash", "translated_subs"]}},
    }
    try:
        with _PublicDL(options, auto_init=False) as dl:
            dl.add_info_extractor(YoutubeIE() if kind == "YouTube" else _AttachedClipIE())
            info = dl.extract_info(url, download=False, process=False)
    except Exception:
        # Extractors can raise arbitrary provider exceptions containing signed URLs.
        raise GustatorError(NO_VIDEO) from None
    if (
        not info
        or info.get("_type") not in (None, "video")
        or "entries" in info
        or info.get("availability") not in (None, "public")
        or info.get("is_private")
        or info.get("is_live")
        or info.get("live_status") in ("is_live", "is_upcoming", "post_live")
        or (info.get("age_limit") or 0) >= 18
    ):
        raise GustatorError(NO_VIDEO)
    return info


def _asset(url: str, kind: Platform) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username is not None:
        return False
    if parsed.path.lower().endswith((".m3u8", ".mpd")) or "tlang" in parse_qs(parsed.query):
        return False
    if kind == "X":
        return parsed.netloc == "video.twimg.com"
    return parsed.netloc in YOUTUBE_HOSTS or parsed.netloc.endswith(".googlevideo.com")


def _original_language(info: dict, formats: list[dict]) -> str | None:
    auto = info.get("automatic_captions") or {}
    for code in auto:
        if code.endswith("-orig"):
            return code.removesuffix("-orig")
    if info.get("language"):
        return info["language"]
    audio = [f for f in formats if f.get("language") and f.get("acodec") != "none"]
    if audio:
        return max(audio, key=lambda f: f.get("language_preference") or 0)["language"]
    return next(iter(auto)) if len(auto) == 1 else None


def _language_matches(expected: str | None, actual: str | None) -> bool:
    if not expected or not actual:
        return True
    return expected.partition("-")[0].lower() == actual.partition("-")[0].lower()


def _tracks(info: dict, language: str | None):
    # yt-dlp also supplies translated tracks and duplicate aliases for XX-orig.
    seen = set()
    for key, origin in (("subtitles", "caption"), ("automatic_captions", "auto-caption")):
        tracks = info.get(key) or {}
        for code in sorted(tracks, key=lambda code: not code.endswith("-orig")):
            if not _language_matches(language, code):
                continue
            for track in tracks[code]:
                url = track.get("url")
                if not url or url in seen or track.get("ext") not in ("srt", "vtt"):
                    continue
                seen.add(url)
                yield origin, url


def remote_video(
    url: str, kind: Platform, settings: Settings, fetch: Fetch, media: Media
) -> Source:
    info = _metadata(url, kind, settings)
    duration = info.get("duration")
    if duration is not None:
        if type(duration) not in (float, int) or not duration > 0:
            raise GustatorError(NO_VIDEO)
        if duration > settings.max_media_seconds:
            raise GustatorError(TOO_LONG)
    formats = info.get("formats") or []
    language = _original_language(info, formats)
    source = {
        "kind": kind,
        "url": url,
        "duration": duration,
        "title": "X clip" if kind == "X" else info.get("title") or "YouTube video",
        "author": info.get("uploader") or info.get("channel") or None,
        "published": info.get("upload_date") or None,
        "coverage": "partial" if kind == "X" else "full",
    }
    partial = None
    for origin, track in _tracks(info, language):
        if not _asset(track, kind):
            continue
        try:
            data, _, final = fetch(track)
            if not _asset(final, kind):
                continue
            captions = caption_track(data, origin, duration)
        except GustatorError:
            continue
        notes = ["Captions only; visuals were not analyzed.", SPEAKERS]
        if origin == "auto-caption":
            notes.append("Automatic captions may contain transcription errors.")
        if duration and not captions.gap:
            return Source(
                **(source | {"coverage": "full"}), segments=captions.segments, notes=notes
            )
        candidate = Source(
            **(source | {"coverage": "partial"}),
            segments=captions.segments,
            notes=[CAPTION_GAP, *notes],
        )
        # A short intro/outro or unknown duration is not a reason to purchase transcription.
        if duration is None or captions.missing_seconds <= TRANSCRIBE_GAP_FRACTION * duration:
            return candidate
        if partial is None:
            partial = candidate

    # Prefer direct original audio, then the smallest muxed clip (common on X).
    for fmt in sorted(formats, key=lambda f: (f.get("vcodec") != "none", f.get("tbr") or 0)):
        link = fmt.get("url")
        if (
            not link
            or not _asset(link, kind)
            or fmt.get("protocol") not in (None, "https")
            or fmt.get("acodec") == "none"
            or fmt.get("fragments")
            or fmt.get("has_drm")
            or (fmt.get("filesize") or 0) > settings.max_download_bytes
            or not _language_matches(language, fmt.get("language"))
        ):
            continue
        try:
            data, mime, final = fetch(link)
        except GustatorError:
            continue
        if not data or mime.startswith("text/") or not _asset(final, kind):
            continue
        # The callback can incur charges. Never retry or switch to preview after this point.
        segments, measured, notes = media(data, f"clip.{fmt.get('ext') or 'mp4'}")
        if not segments:
            raise GustatorError(NO_VIDEO)
        source["duration"] = measured or duration
        return Source(**source, segments=segments, notes=notes)

    if partial:
        return partial
    if kind == "YouTube" and info.get("availability") == "public" and duration:
        source["coverage"] = "preview"
        return Source(**source, segments=[], notes=["No accessible captions or audio transcript."])
    raise GustatorError(NO_VIDEO)
