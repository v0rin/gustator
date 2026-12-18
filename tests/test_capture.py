import pytest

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
