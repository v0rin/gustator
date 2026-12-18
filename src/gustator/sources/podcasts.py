"""Capture one episode, following only publisher-declared feeds, transcripts and audio."""

import re
from collections.abc import Callable
from urllib.parse import urldefrag, urljoin, urlsplit
from xml.etree.ElementTree import Element, ParseError

from bs4 import BeautifulSoup
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from ..domain import ChooseEpisode, Episode, GustatorError, Segment, Source
from .documents import BLOCKED, paragraphs
from .media import CAPTION_GAP, caption_track

type Fetch = Callable[[str], tuple[bytes, str, str]]
type Recording = tuple[list[Segment], float | None, list[str]]
type Media = Callable[[bytes, str], Recording]

RSS = re.compile(rb"<rss\b", re.IGNORECASE)
FEED_LINK = 'link[rel~="alternate" i][type^="application/rss+xml" i][href]'
AUDIO_LINK = (
    'audio[src], audio source[src], [rel~="enclosure" i][type^="audio/" i][href], '
    'meta[property="og:audio"][content]'
)
AUDIO_EXTENSIONS = (".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav")
TRANSCRIPT_TAGS = {
    "{https://podcastindex.org/namespace/1.0}transcript",
    "{https://podcastindex.org/namespace/1.0/}transcript",
}
TIMED_TYPES = {
    "text/vtt",
    "application/x-subrip",
    "application/srt",
    "application/x-srt",
    "text/srt",
}
TRANSCRIPT_TYPES = TIMED_TYPES | {"text/plain", "text/html"}


def _field(node: Element, name: str) -> str | None:
    text = node.findtext(name)
    return text.strip() if text and text.strip() else None


def _link(base: str, value: str | None) -> str:
    if not value or not value.strip():
        raise GustatorError("The podcast contains an empty link.")
    try:
        url = urljoin(base, value.strip())
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname:
            return url
    except ValueError:
        pass
    raise GustatorError("The podcast contains an invalid link.")


def _episode(data: bytes, feed: str, page: str | None, key: str | None) -> tuple[Element, Element]:
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except (DefusedXmlException, ParseError, LookupError, ValueError) as exc:
        raise GustatorError("Cannot read this RSS feed.") from exc
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise GustatorError("No podcast channel found in this feed.")

    choices = []
    matches = []
    for item in channel.findall("item"):
        title = _field(item, "title")
        if not title:
            continue
        link = _field(item, "link")
        # A feed can change between requests. Never select by position or fetch a submitted key.
        choice = Episode(key=_field(item, "guid") or link or title, title=title)
        choices.append(choice)
        if key is not None:
            if key == choice.key:
                matches.append(item)
        elif page and link:
            target = urldefrag(_link(feed, link)).url.rstrip("/")
            if target == urldefrag(page).url.rstrip("/"):
                matches.append(item)
    if not choices:
        raise GustatorError("No episodes found in this feed.")
    if len(matches) != 1:
        raise ChooseEpisode(choices)
    return channel, matches[0]


def _mime(value: str | None) -> str:
    return value.partition(";")[0].strip().lower() if value else ""


def _transcript(data: bytes, mime: str, url: str) -> list[Segment]:
    if mime == "text/html":
        soup = BeautifulSoup(data, "html.parser")
        for tag in soup.select("head, title, header, nav, footer, aside, script, style, form"):
            tag.decompose()
        for tag in soup.select("p, div, li, br"):
            tag.insert_after("\n")
        text = (soup.select_one("article, main") or soup).get_text()
    elif mime == "text/plain":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise GustatorError("The podcast transcript is not UTF-8 text.") from exc
    else:
        raise GustatorError("Unsupported transcript format. Supply plain text, HTML, VTT or SRT.")
    if BLOCKED.search(text.lstrip()):
        raise GustatorError("The podcast transcript is not publicly readable.")
    return paragraphs(text, "transcript")


def _audio(url: str, fetch: Fetch, media: Media) -> Recording:
    data, _, final = fetch(url)
    filename = urlsplit(final).path.rsplit("/", 1)[-1] or "episode"
    segments, duration, notes = media(data, filename)
    if not segments:
        raise GustatorError("The episode contains no readable speech.")
    return segments, duration, notes


def _duration(item: Element) -> float | None:
    value = _field(item, "{*}duration")
    if not value or not re.fullmatch(r"\d{1,7}(?::[0-5]\d){0,2}", value):
        return None
    seconds = 0
    for part in value.split(":"):
        seconds = seconds * 60 + int(part)
    return float(seconds) if seconds else None


def _recording(item: Element, feed: str, fetch: Fetch, media: Media) -> tuple[Recording, bool]:
    for tag in item.findall("{*}transcript"):
        declared = _mime(tag.get("type"))
        if tag.tag not in TRANSCRIPT_TAGS or not tag.get("url"):
            continue
        if declared and declared not in TRANSCRIPT_TYPES:
            continue
        body, mime, final = fetch(_link(feed, tag.attrib["url"]))
        if _mime(mime) == "text/html" and declared and declared != "text/html":
            raise GustatorError("The transcript link returned a web page instead of text.")
        mime = declared or _mime(mime)
        notes = ["Using the publisher's transcript. Audio was not evaluated."]
        if mime in TIMED_TYPES or urlsplit(final).path.lower().endswith((".vtt", ".srt")):
            captions = caption_track(body, "transcript", _duration(item))
            segments, gap = captions.segments, captions.gap
            if gap:
                notes.append(CAPTION_GAP)
        else:
            segments, gap = _transcript(body, mime, final), False
        if not segments:
            raise GustatorError("The episode transcript contains no readable text.")
        return (segments, None, notes), gap

    for tag in item.findall("enclosure"):
        mime = _mime(tag.get("type"))
        if not tag.get("url") or (mime and not mime.startswith("audio/")):
            continue
        url = _link(feed, tag.attrib["url"])
        if mime or urlsplit(url).path.lower().endswith(AUDIO_EXTENSIONS):
            return _audio(url, fetch, media), False
    raise GustatorError("The episode has no supported transcript or audio enclosure.")


def podcast(data: bytes, url: str, episode: str | None, fetch: Fetch, media: Media) -> Source:
    page = None
    if not RSS.search(data):
        page = url
        soup = BeautifulSoup(data, "html.parser")
        alternate = soup.select_one(FEED_LINK)
        if not alternate:
            audio = soup.select_one(AUDIO_LINK)
            if not audio or episode is not None:
                raise GustatorError("No podcast RSS feed or audio found. Supply the episode audio.")
            src = audio.get("src") or audio.get("href") or audio.get("content")
            heading = soup.select_one("h1, title")
            title = heading.get_text(" ", strip=True) if heading else None
            segments, duration, notes = _audio(_link(page, src), fetch, media)
            return Source(
                kind="Podcast",
                title=title or page,
                author=None,
                published=None,
                url=page,
                duration=duration,
                coverage="full",
                notes=notes,
                segments=segments,
            )
        data, _, url = fetch(_link(page, alternate["href"]))

    channel, item = _episode(data, url, page, episode)
    link = _field(item, "link")
    source_url = _link(url, link) if link else url
    (segments, duration, notes), gap = _recording(item, url, fetch, media)
    return Source(
        kind="Podcast",
        title=_field(item, "title"),
        author=_field(item, "{*}author") or _field(channel, "{*}author"),
        published=_field(item, "pubDate"),
        url=source_url,
        duration=duration or _duration(item),
        coverage="partial" if gap else "full",
        notes=notes,
        segments=segments,
    )
