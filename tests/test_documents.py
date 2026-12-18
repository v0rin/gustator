from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from gustator.domain import ChooseEpisode, GustatorError, Segment
from gustator.sources import documents
from gustator.sources.podcasts import podcast

PAGE = "https://show.example/episodes/two"
FEED = "https://show.example/feed.xml"


def test_number_nonblank_lines():
    parts = documents.paragraphs("  First  \n \nSecond\r\nThird\n", "text")
    assert [(p.text, p.location) for p in parts] == [
        ("First", "Paragraph 1"),
        ("Second", "Paragraph 2"),
        ("Third", "Paragraph 3"),
    ]
    assert all(p.origin == "text" and p.start is None and p.speaker is None for p in parts)


def test_article_metadata_and_body_only():
    html = b"""
        <html><head><title>River levels</title><meta name="author" content="Jane Smith">
        <meta property="article:published_time" content="2025-02-03"></head><body>
        <nav><p>Visit other sections</p></nav><article>
        <p>Rain upstream caused the river to rise.</p>
        <p>Water levels are expected to peak on Friday.</p></article>
        <footer><p>Subscribe to our newsletter.</p></footer></body></html>
    """
    source = documents.article(html, PAGE)
    assert (source.title, source.author, source.published) == (
        "River levels",
        "Jane Smith",
        "2025-02-03",
    )
    assert [s.text for s in source.segments] == [
        "Rain upstream caused the river to rise.",
        "Water levels are expected to peak on Friday.",
    ]
    assert all(s.origin == "article" for s in source.segments)


@pytest.mark.parametrize(
    "html",
    [
        b"<html><head><title>Metadata only</title></head><body><nav>News</nav></body></html>",
        b"<html><head><title>Access denied</title></head><body><p>Try later.</p></body></html>",
        b"<html><body><article><p>Subscribe to continue reading.</p></article></body></html>",
        b"<html><body><p>You have reached your monthly article limit.</p></body></html>",
    ],
)
def test_article_rejects_blocked_or_missing_body(html):
    with pytest.raises(GustatorError, match="article"):
        documents.article(html, PAGE)


def make_pdf(*pages: str) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for text in pages:
        page = writer.add_blank_page(200, 200)
        if text:
            page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 50 50 Td ({text}) Tj ET".encode())
            page[NameObject("/Contents")] = stream.flate_encode()
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_pdf_keeps_original_page_numbers_and_reports_missing_pages():
    source = documents.pdf(make_pdf("First.", "", "Last."), None, "notes.pdf")
    assert source.title == "notes.pdf"
    assert source.coverage == "partial"
    assert [(s.text, s.location) for s in source.segments] == [
        ("First.", "Page 1"),
        ("Last.", "Page 3"),
    ]
    assert "Visual content" in " ".join(source.notes)
    assert "OCR" in " ".join(source.notes)
    assert documents.pdf(make_pdf("All."), PAGE, "all.pdf").coverage == "full"


def test_pdf_rejects_scans_broken_files_and_excessive_decompression(monkeypatch):
    with pytest.raises(GustatorError, match="OCR"):
        documents.pdf(make_pdf(""), None, "scan.pdf")
    with pytest.raises(GustatorError, match="Cannot read"):
        documents.pdf(b"not a PDF", None, "broken.pdf")
    monkeypatch.setitem(documents.PDF_LIMITS, "zlib_maximum_output_length", 100)
    with pytest.raises(GustatorError, match="limits"):
        documents.pdf(make_pdf("A" * 1000), None, "compressed.pdf")


def feed(content: str) -> bytes:
    return f"""
        <rss xmlns:podcast="https://podcastindex.org/namespace/1.0"
             xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
          <channel><title>Show</title><itunes:author>Jane Smith</itunes:author>
          <item><title>First</title><link>/episodes/one</link>
            <enclosure type="audio/mpeg" url="/unrelated.mp3"/></item>
          <item><title>Second</title><guid>two</guid><link>{PAGE}</link>
            <pubDate>Sat, 01 Mar 2025 18:00:00 GMT</pubDate><itunes:duration>01:02</itunes:duration>
            <description>Never use this as evidence.</description>{content}</item>
          </channel>
        </rss>
    """.encode()


def unexpected(*args):
    pytest.fail(f"Unexpected fetch or transcription: {args}")


def test_explicit_feed_selection_uses_only_selected_audio():
    data = feed('<enclosure type="audio/mpeg" url="/selected.mp3"/>')
    with pytest.raises(ChooseEpisode) as error:
        podcast(data, FEED, None, unexpected, unexpected)
    first, second = error.value.episodes
    assert (first.title, second.title) == ("First", "Second")
    with pytest.raises(ChooseEpisode):
        podcast(data, FEED, "https://elsewhere.example/", unexpected, unexpected)

    def fetch(url):
        assert url == "https://show.example/selected.mp3"
        return b"recording", "audio/mpeg", "https://cdn.example/file.mp3?id=1"

    def media(data, name):
        assert (data, name) == (b"recording", "file.mp3")
        part = Segment(text="Welcome.", origin="speech", location="00:00", start=0, speaker=None)
        return [part], 64.0, ["Machine transcription"]

    source = podcast(data, FEED, second.key, fetch, media)
    assert (source.title, source.author, source.url) == ("Second", "Jane Smith", PAGE)
    assert source.duration == 64
    assert source.notes == ["Machine transcription"]
    assert [s.text for s in source.segments] == ["Welcome."]


@pytest.mark.parametrize(
    ("mime", "body"),
    [
        ("text/plain", b"Welcome.\n\nGoodbye."),
        ("text/html", b"<nav>Home</nav><main><p>Welcome.</p><p>Goodbye.</p></main>"),
    ],
)
def test_page_matches_link_and_prefers_publisher_transcript(mime, body):
    page = b'<link rel="alternate" type="application/rss+xml" href="/feed.xml">'
    data = feed(
        f'<podcast:transcript type="{mime}" url="words"/>'
        '<enclosure type="audio/mpeg" url="/audio.mp3"/>'
    )
    responses = {
        FEED: (data, "application/rss+xml", "https://cdn.example/show/feed.xml"),
        "https://cdn.example/show/words": (body, mime, "https://cdn.example/show/words"),
    }
    source = podcast(page, PAGE + "/", None, responses.pop, unexpected)
    assert not responses
    assert source.duration == 62
    assert [s.text for s in source.segments] == ["Welcome.", "Goodbye."]
    assert all(s.origin == "transcript" for s in source.segments)


@pytest.mark.parametrize(
    ("mime", "body"),
    [
        ("text/vtt", b"WEBVTT\n\n00:00:02.000 --> 00:00:04.000\nWelcome.\n"),
        ("application/x-subrip", b"1\n00:00:02,000 --> 00:00:04,000\nWelcome.\n"),
    ],
)
def test_timed_podcast_transcript(mime, body):
    data = feed(f'<podcast:transcript type="{mime}" url="captions"/>')
    url = "https://show.example/captions"
    source = podcast(data, FEED, "two", {url: (body, mime, url)}.pop, unexpected)
    (part,) = source.segments
    assert (part.origin, part.start, part.text) == ("transcript", 2.0, "Welcome.")
    assert source.coverage == "partial"  # Four seconds of a 62-second episode.


@pytest.mark.parametrize(
    "html",
    [
        b'<audio><source src="/talk.mp3"></audio>',
        b'<link rel="enclosure" type="audio/mpeg" href="/talk.mp3">',
    ],
)
def test_direct_episode_audio(html):
    url = "https://show.example/talk.mp3"
    audio = {url: (b"audio", "audio/mpeg", url)}

    def media(data, name):
        assert (data, name) == (b"audio", "talk.mp3")
        return documents.paragraphs("Speech.", "speech"), None, []

    source = podcast(b"<title>Talk</title>" + html, PAGE, None, audio.pop, media)
    assert (source.title, source.url, source.segments[0].text) == ("Talk", PAGE, "Speech.")


def test_no_metadata_only_podcast_or_external_entities():
    unrelated = (
        '<transcript xmlns="https://other.example" type="text/plain" url="/other.txt"/>'
        '<enclosure type="image/png" url="/cover.png"/>'
    )
    with pytest.raises(GustatorError, match="no supported"):
        podcast(feed(unrelated), FEED, "two", unexpected, unexpected)
    data = b'<!DOCTYPE rss [<!ENTITY example SYSTEM "https://example.org/entity">]>' + feed("")
    with pytest.raises(GustatorError, match="RSS"):
        podcast(data, FEED, "two", unexpected, unexpected)


def test_unavailable_transcript_does_not_trigger_paid_fallback():
    data = feed(
        '<podcast:transcript type="text/plain" url="/words"/>'
        '<enclosure type="audio/mpeg" url="/audio.mp3"/>'
    )
    url = "https://show.example/words"
    responses = {url: (b"<p>Log in to read</p>", "text/html", url)}
    with pytest.raises(GustatorError, match="transcript"):
        podcast(data, FEED, "two", responses.pop, unexpected)
