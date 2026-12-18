import pytest

from gustator.analysis import valid_discrepancy
from gustator.domain import GustatorError, Submission
from gustator.settings import load_settings
from gustator.sources import canonical_link, capture
from gustator.sources.network import download

URL = "https://x.com/example/status/123"


def test_manual_paired_evidence():
    submission = Submission(
        url=URL,
        post="The cut is certain.",
        file_name=None,
        episode=None,
        text="WEBVTT\n\n00:01.000 --> 00:04.000\n<v Chair>We may cut.",
    )
    result = capture(submission, None, load_settings(), None)
    assert result.coverage == "full"
    post, clip = result.segments
    assert post.origin == "post"
    assert clip.speaker == "Chair"
    assert clip.start == 1


def test_single_paste_is_not_a_transcript():
    submission = Submission(url=URL, post=None, text="Original post", file_name=None, episode=None)
    result = capture(submission, None, load_settings(), None)
    assert result.coverage == "partial"
    assert result.segments[0].origin == "post"


@pytest.mark.parametrize(
    "text",
    [
        "\ufeffWEBVTT\n\n00:01.000 --> 00:04.000\n<v Chair>We may cut.",
        "1\n00:00:01,000 --> 00:00:04,000\n>> Chair: We may cut.",
    ],
)
def test_pasted_timed_clip_uses_oembed_for_post(monkeypatch, text):
    def fetch(url, cfg):
        assert url.startswith("https://publish.x.com/oembed?")
        return (
            b'{"html":"<blockquote><p>A cut is certain.</p></blockquote>"}',
            "application/json",
            url,
        )

    monkeypatch.setattr("gustator.sources.download", fetch)
    source = Submission(url=URL, post=None, text=text, file_name=None, episode=None)
    result = capture(source, None, load_settings(), None)
    post, clip = result.segments
    assert (post.origin, post.text) == ("post", "A cut is certain.")
    assert (clip.origin, clip.speaker, clip.text) == ("transcript", "Chair", "We may cut.")
    assert valid_discrepancy(result, result.segments)


def test_unattributed_cue_cannot_unlock_discrepancy():
    source = Submission(
        url=URL,
        post="A cut is certain.",
        file_name=None,
        episode=None,
        text="WEBVTT\n\n00:01.000 --> 00:04.000\nNote: We may cut.",
    )
    result = capture(source, None, load_settings(), None)
    assert not valid_discrepancy(result, result.segments)


def test_x_gapped_manual_evidence_is_partial():
    source = Submission(
        url=URL,
        post="A cut is certain.",
        file_name=None,
        episode=None,
        text="WEBVTT\n\n02:01.000 --> 02:04.000\n<v Chair>We may cut.",
    )
    assert capture(source, None, load_settings(), None).coverage == "partial"


@pytest.mark.parametrize("path", ["story", "story-about-podcasts", "episode/1", "story?q=podcast"])
def test_article_with_an_embedded_player_uses_text(monkeypatch, path):
    url = f"https://example.org/{path}"
    html = b"""<html><head><link rel="alternate" type="application/rss+xml" href="/feed"></head><body>
        <article><p>The river peaked at noon today after several days of rain.</p>
        <audio src="/advert.mp3"></audio><p>Water levels have since dropped.</p></article></body></html>"""
    monkeypatch.setattr("gustator.sources.download", lambda url, cfg: (html, "text/html", url))
    source = Submission(url=url, post=None, file_name=None, episode=None, text=None)
    assert capture(source, None, load_settings(), None).kind == "Article"


@pytest.mark.parametrize(
    "value", ["file:///tmp/a", "http://127.0.0.1", "http://[::1]", "https://user@example.org"]
)
def test_private_or_invalid_url_rejected(value):
    with pytest.raises(GustatorError, match="public"):
        download(value, load_settings())


def test_yt_short_form():
    assert (
        canonical_link("https://youtu.be/abcdefghijk?si=xyz")
        == "https://www.youtube.com/watch?v=abcdefghijk"
    )
