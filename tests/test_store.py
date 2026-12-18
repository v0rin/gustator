import pytest

from gustator.domain import Brief, GustatorError, Segment, Source
from gustator.store import Store


def test_search_status_and_recovery(tmp_path):
    store = Store(tmp_path)
    key = store.reserve("Test", None, None)
    source = Source(
        title="After the rain",
        author="Anna Doe",
        published=None,
        kind="Article",
        url=None,
        duration=None,
        coverage="full",
        notes=[],
        segments=[],
    )
    brief = Brief.model_validate(
        {
            "summary": "The water rose.",
            "topics": ["Hydrology"],
            "findings": [
                {
                    "category": "Conclusion",
                    "text": "Floods",
                    "citations": [{"segment": 1, "quote": "rain"}],
                }
            ],
        }
    )
    store.complete(key, source, brief, "hash", "model", 1.0)
    store.status(key, "In progress")
    assert store.get(key)["status"] == "In progress"
    assert store.cached("hash")["brief"] == brief
    assert store.list("Rain Anna Hydro", "Article", "In progress")[0]["id"] == key
    assert store.list("Flood", "", "")[0]["id"] == key
    assert not store.list("summary", "", "")  # No JSON field names in the index.
    assert not store.list("Rain", "PDF", "")
    assert not store.list("water", "", "Finished")
    store.reserve("Retry", None, key)
    with pytest.raises(GustatorError, match="already processing"):
        store.reserve("Duplicate", None, key)
    restarted = Store(tmp_path)
    assert restarted.get(key)["state"] == "Interrupted"
    assert restarted.get(key)["brief"] == brief
    store.delete(key)
    assert not store.list("", "", "")
    assert store.reserve("New entry", None, None) != key


def test_delete_retires_cached_speech_only_after_last_use(tmp_path):
    store = Store(tmp_path)
    first = store.reserve("One", None, None)
    second = store.reserve("Two", None, None)
    parts = [Segment(text="Hi", origin="speech", location="00:00:00", start=0, speaker=None)]
    store.save_speech(first, "digest", parts)
    assert store.speech(second, "digest") == parts
    store.fail(first, "Incomplete", [])
    store.delete(first)
    assert store.speech(second, "digest") == parts
    store.fail(second, "Incomplete", [])
    store.delete(second)
    third = store.reserve("Three", None, None)
    assert store.speech(third, "digest") is None
