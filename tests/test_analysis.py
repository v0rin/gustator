import json

import httpx
import pytest

from gustator.analysis import EVIDENCE_ERROR, analyze
from gustator.domain import GustatorError, Segment, Source
from gustator.router import Router
from gustator.settings import load_settings
from gustator.timing import SAMPLE_RATE


@pytest.fixture
def source():
    return Source(
        kind="X",
        title="Rates",
        author="Analyst",
        published=None,
        url="https://x.com/abc/status/1",
        duration=12.0,
        coverage="full",
        notes=[],
        segments=[
            Segment(
                text="She guarantees a cut.",
                origin="post",
                location="Post",
                start=None,
                speaker="Analyst",
            ),
            Segment(
                text="We might cut\nif inflation falls.",
                origin="caption",
                location="00:00:04",
                start=4.0,
                speaker="Chair",
            ),
        ],
    )


@pytest.fixture
def response():
    return {
        "summary": "The speaker makes a conditional forecast.",
        "topics": ["Rates"],
        "findings": [
            {
                "category": "Discrepancy",
                "text": "A possibility is presented as certain.",
                "citations": [
                    {"segment": 1, "quote": "guarantees a cut"},
                    {"segment": 2, "quote": "might cut if inflation falls"},
                ],
            }
        ],
    }


def success(data):
    return httpx.Response(
        200,
        json={
            "usage": {"cost": 0.01},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(data)}}],
        },
    )


def fake_router(data):
    def handler(request):
        calls.append(json.loads(request.content))
        return success(data)

    calls = []
    costs = []
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Router(client, load_settings(), costs.append), calls, costs


def test_quotes_are_original_slices(source, response):
    router, calls, costs = fake_router(response)
    brief = analyze(source, router)
    assert brief.findings[0].citations[1].quote == "might cut\nif inflation falls"
    assert costs == [0.01]
    assert calls[0]["provider"]["require_parameters"]
    assert "tools" not in calls[0]
    assert calls[0]["response_format"]["json_schema"]["strict"]
    assert "Discrepancy" in categories(calls[0])


def categories(payload):
    schema = payload["response_format"]["json_schema"]["schema"]
    return schema["$defs"]["Finding"]["properties"]["category"]["enum"]


@pytest.mark.parametrize(
    "case", ["partial", "unknown", "untimed", "invented", "post_only", "bad_id"]
)
def test_unsubstantiated_comparisons_rejected(case, source, response):
    cites = response["findings"][0]["citations"]
    if case == "partial":
        source = source.model_copy(update={"coverage": "partial"})
    elif case in ("unknown", "untimed"):
        field = "speaker" if case == "unknown" else "start"
        source.segments[1] = source.segments[1].model_copy(update={field: None})
    elif case == "invented":
        cites[1]["quote"] = "We will raise rates."
    elif case == "post_only":
        cites.pop()
    else:
        cites[1]["segment"] = 42
    router, calls, _ = fake_router(response)
    with pytest.raises(GustatorError, match=EVIDENCE_ERROR):
        analyze(source, router)
    assert len(calls) == 1


def test_invalid_limits_and_overlong_brief(source, response):
    with pytest.raises(ValueError):
        load_settings().with_length(600, 300)
    router, calls, _ = fake_router(response)
    router.settings = router.settings.with_length(2, 5)
    with pytest.raises(GustatorError, match="word limit"):
        analyze(source, router)
    assert len(calls) == 1


def test_preview_restricts_spend_and_shape(source, response):
    router, calls, _ = fake_router(response)
    router.settings = router.settings.model_copy(update={"analysis_model": "text/only"})
    video = source.model_copy(
        update={
            "kind": "YouTube",
            "coverage": "preview",
            "duration": 99999.0,
            "segments": [],
            "url": "https://www.youtube.com/watch?v=abcdefghijk",
        }
    )
    with pytest.raises(GustatorError, match="duration"):
        analyze(video, router)
    with pytest.raises(GustatorError, match="spending"):
        analyze(video.model_copy(update={"duration": 1700.0}), router)
    assert not calls
    video = video.model_copy(update={"duration": 120.0})
    with pytest.raises(GustatorError, match="invalid"):
        analyze(video, router)
    assert calls[0]["provider"]["only"] == ["google-ai-studio"]
    assert calls[0]["model"] == router.settings.preview_model
    assert calls[0]["messages"][1]["content"][1]["video_url"]["url"] == video.url


def test_timestamped_speech_with_unknown_speaker():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "endpoints": [
                            {"tag": "test", "pricing": {"prompt": "0.000003", "completion": "0"}}
                        ]
                    }
                },
            )
        data = json.loads(request.content)
        assert data["timestamp_granularities"] == ["segment"]
        assert data["provider"]["only"] == ["test"]
        return httpx.Response(
            200, json={"segments": [{"start": 6.5, "text": "Hello."}], "usage": {"cost": 0.01}}
        )

    router = Router(
        httpx.Client(transport=httpx.MockTransport(handler)), load_settings(), [].append
    )
    (part,) = router.transcribe(b"example", 10.0)
    assert part.speaker is None
    assert part.start == 6.5


@pytest.mark.parametrize("start", [10.0, 10.096, -0.01, 10.5, float("inf")])
def test_speech_skips_blank_segments_and_bounds_mp3_padding(start):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "segments": [{"text": "  \n"}, {"text": "  Last word. ", "start": str(start)}],
                "usage": {"cost": 0.01},
            },
        )

    costs = []
    router = Router(
        httpx.Client(transport=httpx.MockTransport(handler)), load_settings(), costs.append
    )
    router.speech_providers = ["test"]
    if start in (10.0, 10.096):
        (part,) = router.transcribe(b"example", 10.0)
        assert part.text == "Last word." and part.start == 10 - 1 / SAMPLE_RATE
    else:
        with pytest.raises(GustatorError, match="Invalid speech timestamps"):
            router.transcribe(b"example", 10.0)
    assert costs == [0.01]


@pytest.mark.parametrize("origin", ["auto-caption", "speech"])
@pytest.mark.parametrize("category", ["Framing", "Discrepancy"])
def test_machine_speech_cannot_ground_a_warning(source, response, origin, category):
    source.segments[1] = source.segments[1].model_copy(update={"origin": origin})
    response["findings"][0]["category"] = category
    router, calls, _ = fake_router(response)
    with pytest.raises(GustatorError):
        analyze(source, router)
    metadata = json.loads(calls[0]["messages"][1]["content"].splitlines()[0])
    assert not metadata["allow_framing"] and not metadata["allow_discrepancy"]
    assert set(categories(calls[0])).isdisjoint({"Framing", "Discrepancy"})


def test_mixed_machine_and_human_captions_disable_discrepancy(source, response):
    source.segments.append(source.segments[1].model_copy(update={"origin": "speech"}))
    router, calls, _ = fake_router(response)
    with pytest.raises(GustatorError, match=EVIDENCE_ERROR):
        analyze(source, router)
    assert "Discrepancy" not in categories(calls[0])


def test_multisection_budget_reserves_synthesis_before_paid_selection(source, response):
    router, calls, costs = fake_router(response)
    router.settings = router.settings.model_copy(
        update={"max_text_chars": 200, "max_job_usd": 0.15}
    )
    with pytest.raises(GustatorError, match="spending limit"):
        analyze(source, router)
    assert not calls and not costs


def test_selected_evidence_must_include_both_sides_to_offer_discrepancy(source, response):
    source.segments.insert(0, source.segments[1].model_copy(update={"text": "Other context."}))
    response["findings"][0].update(
        category="Conclusion",
        text="The forecast is conditional.",
        citations=[{"segment": 3, "quote": "might cut"}],
    )
    requests = []

    def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if payload["response_format"]["json_schema"]["name"] == "Selection":
            first = json.loads(payload["messages"][1]["content"].splitlines()[0])
            return success({"segments": [first["id"]]})
        return success(response)

    cfg = load_settings().model_copy(update={"max_text_chars": 330})
    router = Router(httpx.Client(transport=httpx.MockTransport(handler)), cfg, [].append)
    analyze(source, router)
    assert len(requests) == 3
    header, *lines = map(json.loads, requests[-1]["messages"][1]["content"].splitlines())
    assert [line["id"] for line in lines] == [1, 3]
    assert not header["allow_discrepancy"]
    assert "Framing" in categories(requests[-1]) and "Discrepancy" not in categories(requests[-1])


def test_large_sources_keep_original_references(source, response):
    def handler(request):
        payload = json.loads(request.content)
        schema = payload["response_format"]["json_schema"]["name"]
        if schema == "Selection":
            return success(
                {"segments": [json.loads(payload["messages"][1]["content"].splitlines()[0])["id"]]}
            )
        return success(response)

    source.segments.insert(1, source.segments[0].model_copy(update={"text": "a" * 250}))
    response["findings"][0]["citations"][1]["segment"] = 3
    cfg = load_settings().model_copy(update={"max_text_chars": 500})
    router = Router(httpx.Client(transport=httpx.MockTransport(handler)), cfg, [].append)
    assert analyze(source, router).findings[0].citations[1].segment == 3
    assert router.cost == pytest.approx(0.03)
