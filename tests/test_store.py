from gustator.domain import Brief, Source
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
    assert not store.list("Rain", "PDF", "")
    assert not store.list("water", "", "Finished")
    store.reserve("Retry", None, key)
    restarted = Store(tmp_path)
    assert restarted.get(key)["state"] == "Interrupted"
    assert restarted.get(key)["brief"] == brief
    store.delete(key)
    assert not store.list("", "", "")
