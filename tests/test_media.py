import json
import wave
from contextlib import nullcontext
from io import BytesIO
from unittest.mock import Mock

import httpx
import pytest
from yt_dlp import YoutubeDL

from gustator.domain import GustatorError, Segment
from gustator.settings import load_settings
from gustator.sources.media import CAPTION_GAP, caption_track, process_audio, remote_video
from gustator.timing import SAMPLE_RATE

YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
POST = "https://x.com/example/status/12345"
MANUAL = "https://www.youtube.com/api/timedtext?lang=fr"
AUTO = MANUAL + "&kind=asr"
AUDIO = "https://media.googlevideo.com/audio.m4a"
VTT = b"WEBVTT\n\n00:02.250 --> 00:03.000\n<v Jane Doe>Bonjour !"
SPEECH = Segment(text="Hi", origin="speech", location="00:00:00", start=0.25, speaker=None)


def unexpected(*args):
    pytest.fail("Unexpected download or transcription")


def test_srt_locations_and_speakers():
    data = (
        b"1\r\n00:03:04,750 --> 00:03:05,000\r\n>> ALICE: <b>Tea</b> &amp; coffee\r\n\r\n"
        b"2\r\n00:03:05,000 --> 00:03:06,000\r\nCoffee, please."
    )
    track = caption_track(data, "transcript", None)
    first, second = track.segments
    assert track.gap
    assert (first.location, first.start) == ("00:03:04", 184.75)
    assert (first.text, first.speaker, first.origin) == ("Tea & coffee", "ALICE", "transcript")
    assert (second.text, second.speaker) == ("Coffee, please.", None)


@pytest.mark.parametrize("origin", ["caption", "transcript", "auto-caption"])
@pytest.mark.parametrize("prefix", ["Note:", "Step 1:", "Chair:"])
def test_colons_are_preserved_not_interpreted_as_speakers(origin, prefix):
    text = f"{prefix} Rates may change."
    data = f"WEBVTT\n\n00:00.000 --> 00:03.000\n{text}".encode()
    (part,) = caption_track(data, origin, 3).segments
    assert part.speaker is None and part.text == text


def test_auto_caption_never_promotes_plain_text_to_speaker():
    text = ">> Chair: We might cut."
    data = f"WEBVTT\n\n00:00.000 --> 00:03.000\n{text}".encode()
    (part,) = caption_track(data, "auto-caption", 3).segments
    assert part.speaker is None and part.text == text


def test_closing_voice_tag_ends_attribution():
    data = b"WEBVTT\n\n00:00.000 --> 00:03.000\n<v Chair>We might cut.</v> Note: not certain."
    voice, note = caption_track(data, "caption", 3).segments
    assert voice.speaker == "Chair" and voice.text == "We might cut."
    assert note.speaker is None and note.text == "Note: not certain."


def test_vtt_removes_rolling_overlap_but_not_new_speakers_or_later_repeats():
    data = b"""WEBVTT

00:00.000 --> 00:01.000 align:start
<v.a Jane Doe>Hello<00:00:00.300><c> dear</c><00:00:00.500><c> friend</c>

NOTE ignore me

cue-two
00:01.000 --> 00:02.000
<v Jane Doe>dear friend
welcome

00:02.000 --> 00:02.500
<v Jane Doe>welcome

00:02.500 --> 00:03.000
<v John>welcome

00:06.000 --> 00:07.000
<v John>welcome
"""
    track = caption_track(data, "auto-caption", None)
    assert not track.gap
    assert [(p.text, p.speaker, p.start) for p in track.segments] == [
        ("Hello dear friend", "Jane Doe", 0),
        ("welcome", "Jane Doe", 1),
        ("welcome", "John", 2.5),
        ("welcome", "John", 6),
    ]


@pytest.fixture
def wav():
    buffer = BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        writer.writeframes(bytes(80000))
    return buffer.getvalue()


@pytest.mark.parametrize(("seconds", "limit"), [(1, 24000), (2, 7500)])
def test_real_mp3_chunks_preserve_absolute_audio_time_and_size_limits(wav, seconds, limit):
    cfg = load_settings().model_copy(
        update={"audio_chunk_seconds": seconds, "max_audio_chunk_bytes": limit}
    )
    transcribe = Mock(return_value=[SPEECH])
    parts, total, notes = process_audio(wav, "../../ignored.mp4", cfg, transcribe)
    chunks = [call.args for call in transcribe.call_args_list]
    assert total == 2.5
    assert [length for _, length in chunks] == [1, 1, 0.5]
    assert all(mp3.startswith(b"ID3") and len(mp3) <= limit for mp3, _ in chunks)
    assert [p.start for p in parts] == [0.25, 1.25, 2.25]
    assert [p.location for p in parts] == ["00:00:00", "00:00:01", "00:00:02"]
    assert "audio only" in str(notes).lower() and "speaker" in str(notes).lower()


def test_media_limits_and_indirect_inputs_rejected_before_billing(wav):
    cfg = load_settings()
    with pytest.raises(GustatorError, match="duration"):
        process_audio(wav, "a.wav", cfg.model_copy(update={"max_media_seconds": 1}), unexpected)
    with pytest.raises(GustatorError, match="download"):
        process_audio(wav, "a.wav", cfg.model_copy(update={"max_download_bytes": 1}), unexpected)
    with pytest.raises(GustatorError, match="FFmpeg"):
        process_audio(b"ffconcat version 1.0\nfile 'other.wav'\n", "a.mp3", cfg, unexpected)


def test_padded_speech_stays_inside_original_pcm_chunks(wav):
    def transcribe(audio, duration):
        return [SPEECH.model_copy(update={"start": duration + 0.096})]

    cfg = load_settings().model_copy(update={"audio_chunk_seconds": 1})
    parts, duration, _ = process_audio(wav, "clip.wav", cfg, transcribe)
    assert duration == 2.5
    assert [p.start for p in parts] == pytest.approx([t - 1 / SAMPLE_RATE for t in (1, 2, 2.5)])
    assert [p.location for p in parts] == ["00:00:00", "00:00:01", "00:00:02"]


@pytest.fixture
def video(monkeypatch):
    info = {
        "title": "Hello",
        "availability": "public",
        "duration": 12,
        "formats": [{"url": AUDIO, "ext": "m4a", "vcodec": "none"}],
    }

    def extract(dl, url, download, process):
        assert dl.params["noplaylist"] and not dl.params["geo_bypass"]
        assert not download and not process
        return info

    monkeypatch.setattr(YoutubeDL, "extract_info", extract)
    return info


@pytest.mark.parametrize("usable", [True, False])
def test_original_human_then_original_auto_before_audio(video, usable):
    video["duration"] = 3
    video["subtitles"] = {
        "en": [{"url": MANUAL + "&tlang=en", "ext": "vtt"}],
        "fr": [{"url": MANUAL, "ext": "vtt"}],
    }
    video["automatic_captions"] = {
        "en": [{"url": AUTO + "&tlang=en", "ext": "vtt"}],
        "fr-orig": [{"url": AUTO, "ext": "vtt"}],
    }
    fetch = Mock(side_effect=lambda u: (VTT if usable or u == AUTO else b"", "text/vtt", u))
    result = remote_video(YOUTUBE, "YouTube", load_settings(), fetch, unexpected)
    assert [c.args[0] for c in fetch.call_args_list] == ([MANUAL] if usable else [MANUAL, AUTO])
    assert result.segments[0].origin == ("caption" if usable else "auto-caption")
    assert result.segments[0].speaker == "Jane Doe"


def test_truncated_track_prefers_complete_audio_or_discloses_gap(video):
    video["subtitles"] = {"fr": [{"url": MANUAL, "ext": "vtt"}]}
    fetch = Mock(
        side_effect=lambda url: (
            (VTT, "text/vtt", url) if url == MANUAL else (b"mp4", "audio/mp4", url)
        )
    )
    media = Mock(return_value=([SPEECH], 12, ["Audio only."]))
    result = remote_video(YOUTUBE, "YouTube", load_settings(), fetch, media)
    assert result.segments == [SPEECH]
    media.assert_called_once()
    video["formats"] = []
    partial = remote_video(YOUTUBE, "YouTube", load_settings(), fetch, unexpected)
    assert partial.coverage == "partial" and CAPTION_GAP in partial.notes


@pytest.mark.parametrize(
    ("duration", "start", "end"),
    [
        (600, "00:35", "10:00"),
        (600, "00:00", "09:25"),
        (60, "00:00", "00:56"),
        (None, "00:00", "00:56"),
    ],
)
def test_minor_or_unverified_gap_keeps_captions_without_buying_speech(video, duration, start, end):
    video["duration"] = duration
    video["subtitles"] = {"fr": [{"url": MANUAL, "ext": "vtt"}]}
    data = f"WEBVTT\n\n{start}.000 --> {end}.000\n<v Chair>Possible.".encode()
    fetch = Mock(return_value=(data, "text/vtt", MANUAL))
    result = remote_video(YOUTUBE, "YouTube", load_settings(), fetch, unexpected)
    assert result.coverage == "partial" and CAPTION_GAP in result.notes
    assert result.segments[0].origin == "caption"
    fetch.assert_called_once_with(MANUAL)


def test_original_audio_matches_regional_language_subtags(video):
    video["language"] = "fr-FR"
    video["formats"][0]["language"] = "fr"
    video["formats"].insert(0, {"language": "en-US", "url": AUDIO + "?dub", "vcodec": "none"})
    fetch = Mock(return_value=(b"audio", "audio/mp4", AUDIO))
    media = Mock(return_value=([SPEECH], 12, ["Audio only."]))
    result = remote_video(YOUTUBE, "YouTube", load_settings(), fetch, media)
    fetch.assert_called_once_with(AUDIO)
    assert result.segments == [SPEECH]


def test_x_track_requires_verified_extent(video):
    clip = "https://video.twimg.com/captions.vtt"
    video["subtitles"] = {"fr": [{"url": clip, "ext": "vtt"}]}
    fetch = Mock(return_value=(VTT, "text/vtt", clip))
    for duration, expected in [(3, "full"), (None, "partial"), (12, "partial")]:
        video["duration"] = duration
        source = remote_video(POST, "X", load_settings(), fetch, unexpected)
        assert source.coverage == expected


def test_audio_attempt_is_terminal_even_if_public_video_could_be_previewed(video):
    video["formats"].insert(0, {"url": AUDIO + "?muxed", "vcodec": "avc1"})
    fetch = Mock(return_value=(b"audio", "audio/mp4", AUDIO))
    media = Mock(side_effect=GustatorError("Transcription failed"))
    with pytest.raises(GustatorError, match="Transcription failed"):
        remote_video(YOUTUBE, "YouTube", load_settings(), fetch, media)
    fetch.assert_called_once_with(AUDIO)
    media.assert_called_once_with(b"audio", "clip.m4a")


def test_preview_only_without_evidence_on_public_youtube(video):
    video["formats"] = [{"url": "https://example.org/external.mp4"}]
    result = remote_video(YOUTUBE, "YouTube", load_settings(), unexpected, unexpected)
    assert (result.coverage, result.segments, result.duration) == ("preview", [], 12)


def test_provider_messages_do_not_escape(monkeypatch):
    extract = Mock(side_effect=RuntimeError("private provider detail: " + YOUTUBE))
    monkeypatch.setattr(YoutubeDL, "extract_info", extract)
    with pytest.raises(GustatorError) as error:
        remote_video(YOUTUBE, "YouTube", load_settings(), unexpected, unexpected)
    assert YOUTUBE not in str(error.value) and "provider detail" not in str(error.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"availability": None, "formats": []},
        {"availability": "private"},
        {"duration": None, "formats": []},
        {"duration": 0},
        {"duration": 1_000_000},
        {"is_live": True},
        {"_type": "playlist"},
        {"_type": "url", "url": "https://example.org/external.mp4"},
    ],
)
def test_no_preview_for_unverified_or_disallowed_metadata(video, changes):
    video.update(changes)
    with pytest.raises(GustatorError):
        remote_video(YOUTUBE, "YouTube", load_settings(), unexpected, unexpected)


@pytest.mark.parametrize("scenario", ["captions", "preview", "unlisted"])
def test_youtube_extractor_with_offline_player_responses(monkeypatch, scenario):
    player = {
        "playabilityStatus": {"status": "OK"},
        "videoDetails": {
            "videoId": "abcdefghijk",
            "title": "Rivers",
            "lengthSeconds": "3",
            "isPrivate": False,
            "isLiveContent": False,
            "author": "Earth",
        },
        "microformat": {
            "playerMicroformatRenderer": {
                "isUnlisted": scenario == "unlisted",
                "isFamilySafe": True,
            }
        },
    }
    if scenario == "captions":
        track = {
            "languageCode": "fr",
            "baseUrl": MANUAL,
            "name": {"simpleText": "French"},
            "vssId": ".fr",
        }
        player["captions"] = {"playerCaptionsTracklistRenderer": {"captionTracks": [track]}}
    initial = {"contents": {"twoColumnWatchNextResults": {"results": {}}}}

    def stream(method, url, **kwargs):
        assert url.startswith("https://www.youtube.com/")
        assert not kwargs["follow_redirects"]
        assert not {"authorization", "cookie", "user-agent"} & set(
            map(str.lower, kwargs["headers"])
        )
        if method == "GET":
            body = (
                f"<html><script>var ytInitialPlayerResponse = {json.dumps(player)};"
                f"var ytInitialData = {json.dumps(initial)};</script></html>"
            )
        else:
            body = json.dumps(initial if "/next?" in url else player)
        return nullcontext(httpx.Response(200, content=body, request=httpx.Request(method, url)))

    def fetch(url):
        assert url.startswith(MANUAL)
        return VTT, "text/vtt", url

    monkeypatch.setattr(httpx, "stream", stream)
    if scenario == "unlisted":
        with pytest.raises(GustatorError):
            remote_video(YOUTUBE, "YouTube", load_settings(), unexpected, unexpected)
        return
    result = remote_video(YOUTUBE, "YouTube", load_settings(), fetch, unexpected)
    assert (result.title, result.duration) == ("Rivers", 3)
    if scenario == "captions":
        assert result.coverage == "full" and result.segments[0].text == "Bonjour !"
    else:
        assert result.coverage == "preview" and not result.segments


def test_x_uses_only_its_own_attachment_with_offline_extractor(monkeypatch):
    clip = "https://video.twimg.com/clip.mp4"

    def attachment(url):
        return {"type": "video", "video_info": {"variants": [{"url": url}]}}

    status = {
        "text": "not evidence",
        "mediaDetails": [attachment(clip)],
        "quoted_tweet": {"mediaDetails": [attachment(clip + "?quoted")]},
    }

    def stream(method, url, **kwargs):
        assert url.startswith("https://cdn.syndication.twimg.com/tweet-result?")
        assert not kwargs["follow_redirects"]
        headers = set(map(str.lower, kwargs["headers"]))
        assert not {"authorization", "cookie", "user-agent"} & headers
        return nullcontext(httpx.Response(200, json=status, request=httpx.Request(method, url)))

    monkeypatch.setattr(httpx, "stream", stream)
    fetch = Mock(return_value=(b"clip", "video/mp4", clip))
    media = Mock(return_value=([SPEECH], 10, ["Audio only."]))
    source = remote_video(POST, "X", load_settings(), fetch, media)
    fetch.assert_called_once_with(clip)
    assert source.coverage == "partial" and source.segments == [SPEECH]
    status.pop("mediaDetails")
    with pytest.raises(GustatorError):
        remote_video(POST, "X", load_settings(), unexpected, unexpected)
