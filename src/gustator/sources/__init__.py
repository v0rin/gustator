"""Resolve submissions to one evidence snapshot before any brief is requested."""

import json
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup

from ..domain import GustatorError, Segment, Source, Submission
from ..settings import Settings
from .documents import article, paragraphs, pdf
from .media import CAPTION_GAP, caption_track, process_audio, remote_video
from .network import download, public_link
from .podcasts import FEED_LINK, podcast

YOUTUBE = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"}
X = {"x.com", "twitter.com", "www.x.com", "www.twitter.com", "mobile.twitter.com"}
X_PATH = re.compile(r"/(\w+)/status/(\d+)(?:/video/\d+)?/?")
YOUTUBE_ID = re.compile(r"[\w-]{11}", re.ASCII)
MEDIA_FORMATS = {".m4a", ".mp3", ".mp4", ".mov", ".wav", ".webm", ".mkv", ".ogg", ".flac", ".opus"}
CAPTION_FORMATS = {".srt", ".vtt"}
SRT_CUE = re.compile(r"^\s*\d+:\d{2}:\d{2}[.,]\d+\s+-->", re.MULTILINE)
TITLE_LIMIT = 100
TRANSCRIPT_NOTE = "Supplied transcript. Visual content was not assessed."
POST_ONLY = "Post text only. No thread or attached media was analyzed."
INCOMPLETE = "Post text may be incomplete. Paste the full post to compare it with the clip."
NO_CONTENT = "No usable source. Supply text, a transcript or an accessible media file."


def canonical_link(value: str) -> str:
    url = public_link(value)
    parsed = urlsplit(url)
    if parsed.hostname in X:
        match = X_PATH.fullmatch(parsed.path)
        if not match:
            raise GustatorError("Link to a single X post, or paste the full thread.")
        return f"https://x.com/{match[1]}/status/{match[2]}"
    if parsed.hostname in YOUTUBE:
        if parsed.path == "/watch":
            keys = parse_qs(parsed.query).get("v")
            key = keys[0] if keys else ""
        elif parsed.hostname == "youtu.be" or parsed.path.startswith(
            ("/shorts/", "/live/", "/embed/")
        ):
            key = parsed.path.strip("/").split("/")[-1]
        else:
            key = ""
        if not YOUTUBE_ID.fullmatch(key):
            raise GustatorError("Link to a single public YouTube video.")
        return f"https://www.youtube.com/watch?v={key}"
    return url


def decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        raise GustatorError("Supply UTF-8 encoded text.") from exc


def text_source(text: str, url: str | None, name: str | None) -> Source:
    text = text.removeprefix("\ufeff")
    timed = text.startswith("WEBVTT") or SRT_CUE.search(text)
    if timed:
        captions = caption_track(text.encode(), "transcript", None)
        parts, gap = captions.segments, captions.gap
        notes = [TRANSCRIPT_NOTE]
        if gap:
            notes.append(CAPTION_GAP)
    else:
        parts, gap = paragraphs(text, "text"), False
        notes = ["Based on the supplied text."]
    if not parts:
        raise GustatorError(NO_CONTENT)
    return Source(
        title=name if name else parts[0].text[:TITLE_LIMIT],
        author=None,
        published=None,
        kind="Text",
        url=url,
        duration=None,
        coverage="partial" if gap else "full",
        segments=parts,
        notes=notes,
    )


def _x_post(url: str, fetch: Callable) -> tuple[str, str | None, bool]:
    query = urlencode({"url": url, "omit_script": "true", "hide_thread": "true"})
    data, _, _ = fetch("https://publish.x.com/oembed?" + query)
    try:
        payload = json.loads(data)
        post = BeautifulSoup(payload["html"], "html.parser").select_one("blockquote p")
        if not post:
            raise GustatorError(NO_CONTENT)
        text = post.get_text(" ", strip=True)
        complete = not re.search(r"…|\.{3}|show more", text, re.I)
        return text, payload.get("author_name"), complete
    except (ValueError, KeyError, TypeError) as exc:
        raise GustatorError("Could not read this X post. Paste its text.") from exc


def _x_source(url, submission, clip, fetch, video):
    author = None
    post = submission.post
    if submission.text and not post and clip.segments[0].origin == "text":
        # Plain text is the post; timed pastes are clip evidence, just like uploaded cues.
        post, clip = submission.text, None
    complete = bool(post)
    if not post:
        try:
            post, author, complete = _x_post(url, fetch)
        except GustatorError:
            post = None
    if not clip and not submission.text:
        try:
            clip = video(url, "X")
        except NoClip:
            if not post:
                raise
    if not post and not clip:
        raise GustatorError(NO_CONTENT)
    parts = []
    if post:
        parts.append(
            Segment(text=post, origin="post", location="X post", speaker=author, start=None)
        )
    notes = list(clip.notes) if clip else [POST_ONLY]
    if not complete:
        notes.append(INCOMPLETE)
    if clip:
        parts.extend(clip.segments)
    return Source(
        title=post[:TITLE_LIMIT] if post else clip.title,
        kind="X",
        author=author,
        url=url,
        published=clip.published if clip else None,
        duration=clip.duration if clip else None,
        coverage="full" if complete and clip and clip.coverage == "full" else "partial",
        notes=notes,
        segments=parts,
    )


class NoClip(GustatorError):
    """An optional media lookup failed before any transcription was attempted."""


def capture(
    submission: Submission,
    upload: bytes | None,
    cfg: Settings,
    transcribe: Callable[[bytes, float], list[Segment]],
) -> Source:
    url = canonical_link(submission.url) if submission.url else None
    host = urlsplit(url).hostname if url else None
    fetch = partial(download, cfg=cfg)
    transcribing = False

    def media(data, name):
        nonlocal transcribing
        transcribing = True
        return process_audio(data, name, cfg, transcribe)

    def video(link, kind):
        try:
            return remote_video(link, kind, cfg, fetch, media)
        except GustatorError as exc:
            if transcribing:
                raise
            raise NoClip(str(exc)) from exc

    def local(data, name, mime):
        ext = Path(name).suffix.lower()
        if ext == ".pdf" or data.startswith(b"%PDF") or mime == "application/pdf":
            return pdf(data, url, name)
        if ext in CAPTION_FORMATS | {".md", ".txt"} or mime in ("text/plain", "text/vtt"):
            return text_source(decode(data), url, name)
        if ext in MEDIA_FORMATS or mime.startswith(("audio/", "video/")):
            parts, duration, notes = media(data, name)
            return Source(
                title=name,
                kind="Media",
                author=None,
                url=url,
                published=None,
                duration=duration,
                coverage="full",
                notes=notes,
                segments=parts,
            )
        raise GustatorError("Unsupported file. Supply text, SRT, VTT, PDF, audio or video.")

    manual = None
    if submission.file_name and upload:
        manual = local(upload, submission.file_name, "")
    elif submission.text:
        manual = text_source(submission.text, url, None)
    if host in X:
        return _x_source(url, submission, manual, fetch, video)
    if manual:
        if host in YOUTUBE:
            return manual.model_copy(update={"kind": "YouTube"})
        return manual
    if not url:
        raise GustatorError(NO_CONTENT)
    if host in YOUTUBE:
        return video(url, "YouTube")
    data, mime, final = fetch(url)
    path = Path(urlsplit(final).path)
    if (
        mime.startswith(("audio/", "video/"))
        or mime in ("text/plain", "text/vtt", "application/pdf")
        or path.suffix.lower() in MEDIA_FORMATS | CAPTION_FORMATS | {".pdf", ".txt"}
        or data.startswith(b"%PDF")
    ):
        return local(data, path.name or final, mime)
    if "xml" in mime and "html" not in mime or re.search(rb"<(?:rss|feed)\b", data[:2048], re.I):
        return podcast(data, final, submission.episode, fetch, media)
    html = BeautifulSoup(data, "html.parser")
    article_page = html.select_one('article, meta[property="og:type"][content="article"]')
    episode_page = html.select_one(
        'meta[property="og:type"][content="music.song"], [itemtype$="/PodcastEpisode"]'
    )
    if (
        submission.episode
        or html.select_one('meta[property="og:audio"], link[rel="enclosure"][type^="audio/"]')
        or (episode_page and (html.select_one(FEED_LINK) or html.select_one("audio")))
        or (not article_page and html.select_one("audio"))
        or (
            not article_page
            and html.select_one(FEED_LINK)
            and {"podcast", "podcasts", "episode", "episodes"}.intersection(path.parts)
        )
    ):
        return podcast(data, final, submission.episode, fetch, media)
    return article(data, final)
