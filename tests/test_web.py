import json
from contextlib import contextmanager

import httpx
from fastapi.testclient import TestClient

from gustator.examples import install_examples
from gustator.settings import load_settings
from gustator.store import Store
from gustator.web import create_app

ORIGIN = "http://127.0.0.1:8765"
FAKE_KEY = "test-only-not-connected"


@contextmanager
def browser(store, handler):
    app = create_app(load_settings(), store, FAKE_KEY, httpx.MockTransport(handler))
    with TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN}) as client:
        yield client


def closed(request):
    raise AssertionError("Unexpected paid request")


def test_local_only_settings_and_examples(tmp_path):
    store = Store(tmp_path)
    install_examples(store)
    with browser(store, closed) as client:
        library = client.get("/")
        assert "Do rate cuts" in library.text
        assert library.headers["Referrer-Policy"] == "same-origin"
        assert "Evidence (1)" in client.get("/brief/3").text
        assert (
            client.post("/examples/remove", headers={"origin": "https://not.local"}).status_code
            == 403
        )
        assert client.get("/", headers={"host": "external.example"}).status_code == 400
        assert FAKE_KEY not in client.get("/").text
        assert "library is empty" in client.post("/examples/remove").text
        assert (
            "positive word limits"
            in client.post("/settings", data={"target": 200, "maximum": 100}).text
        )
        response = client.post(
            "/settings", data={"target": 100, "maximum": 150, "disconnect": "yes"}
        )
        assert "100 words" in response.text
        assert "Connect OpenRouter" in client.post("/create", data={"text": "Hello"}).text
        assert not store.list("", "", "")
    assert Store(tmp_path).settings(load_settings()).max_words == 150


def test_jobs_search_status_and_cache(tmp_path):
    store = Store(tmp_path)
    text = "Changes are possible.\n<script>alert('x')</script>"
    calls = []

    def handler(request):
        calls.append(request)
        response = {
            "summary": "Change is possible.",
            "topics": ["Uncertainty"],
            "findings": [
                {
                    "category": "Conclusion",
                    "text": "There is no guarantee.",
                    "citations": [{"segment": 1, "quote": "Changes are possible."}],
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                "usage": {"cost": 0.001},
                "choices": [
                    {"message": {"content": json.dumps(response)}, "finish_reason": "stop"}
                ],
            },
        )

    with browser(store, handler) as client:
        for _ in range(2):
            response = client.post("/create", data={"text": text}, follow_redirects=False)
            assert response.status_code == 303
    assert len(calls) == 1
    assert store.get(1)["cost"] == 0.001
    assert store.get(2)["cost"] == 0
    with browser(store, closed) as client:
        page = client.get("/brief/1").text
        assert "Changes are possible." in page and "<script>alert" not in page
        assert store.get(1)["status"] == "Unreviewed"
        client.post("/brief/1/status", data={"status": "Finished"})
        cards = client.get("/?q=uncertainty&status=Finished", headers={"HX-Request": "true"})
        assert 'href="/brief/1?q=uncertainty&amp;status=Finished"' in cards.text
        assert 'href="/brief/2' not in cards.text
        assert "<!doctype html>" not in cards.text
        client.post("/brief/1/delete")
        assert client.get("/brief/1").status_code == 404


def test_filters_survive_navigation_and_history_restore(tmp_path):
    store = Store(tmp_path)
    install_examples(store)
    with browser(store, closed) as client:
        params = {"q": "rate cuts", "kind": "Article", "status": "", "unrelated": "ignored"}
        response = client.get("/", params=params, headers={"HX-Request": "true"})
        query = "?q=rate+cuts&kind=Article"
        escaped = query.replace("&", "&amp;")
        assert response.headers["HX-Replace-Url"] == "/" + query
        assert f'href="/brief/3{escaped}"' in response.text
        detail = client.get("/brief/3" + query)
        assert f'href="/{escaped}"' in detail.text
        assert f'action="/brief/3/status{escaped}"' in detail.text
        changed = client.post("/brief/3/status" + query, data={"status": "Finished"})
        assert str(changed.url) == ORIGIN + "/brief/3" + query
        restored = client.get(
            "/" + query, headers={"HX-Request": "true", "HX-History-Restore-Request": "true"}
        )
        assert "<!doctype html>" in restored.text and 'value="rate cuts"' in restored.text
        assert restored.text.count('class="card"') == 1
        assert client.get("/", headers={"HX-Request": "true"}).headers["HX-Replace-Url"] == "/"


def test_failed_capture_shows_manual_path(tmp_path):
    store = Store(tmp_path)
    with browser(store, closed) as client:
        client.post("/create", files={"file": ("invalid.pdf", b"not a PDF")})
    with browser(store, closed) as client:
        result = client.get("/brief/1", headers={"HX-Request": "true"}).text
        assert "Needs input" in result and "Supply the source" in result
        assert 'name="existing" value="1"' in result
    assert store.get(1)["brief"] is None


def test_episode_picker_analyzes_only_selected_transcript_in_same_entry(tmp_path, monkeypatch):
    store = Store(tmp_path)
    feed = "https://example.org/feed"
    transcript = "https://example.org/two.txt"
    rss = b"""<rss xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel>
        <item><title>First</title><guid>one</guid><enclosure url="/one.mp3"/></item>
        <item><title>Second</title><guid>two</guid>
        <podcast:transcript type="text/plain" url="/two.txt"/></item></channel></rss>"""
    sources = {feed: (rss, "application/rss+xml"), transcript: (b"Possible cuts.", "text/plain")}
    fetched = []

    def download(url, cfg):
        fetched.append(url)
        return *sources[url], url

    def handler(request):
        content = json.loads(request.content)["messages"][1]["content"]
        assert "Possible cuts." in content and "First" not in content
        brief = {
            "summary": "Cuts are possible.",
            "topics": ["Rates"],
            "findings": [
                {
                    "category": "Conclusion",
                    "text": "No guarantee.",
                    "citations": [{"segment": 1, "quote": "Possible cuts."}],
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                "usage": {"cost": 0.001},
                "choices": [{"message": {"content": json.dumps(brief)}, "finish_reason": "stop"}],
            },
        )

    monkeypatch.setattr("gustator.sources.download", download)
    with browser(store, closed) as client:
        client.post("/create", data={"url": feed})
    assert store.get(1)["state"] == "Choose episode"
    with browser(store, handler) as client:
        assert '<option value="two">Second</option>' in client.get("/brief/1").text
        client.post("/create", data={"url": feed, "existing": 1, "episode": "two"})
    assert fetched == [feed, feed, transcript]
    (row,) = store.list("", "", "")
    assert (row["id"], row["kind"], row["title"], row["state"]) == (1, "Podcast", "Second", "Ready")


def test_youtube_preview_upgrade_reuses_entry_and_reading_status(tmp_path, monkeypatch):
    store = Store(tmp_path)
    url = "https://www.youtube.com/watch?v=abcdefghijk"
    monkeypatch.setattr(
        "gustator.sources.media._metadata",
        lambda *args: {"title": "Rates", "availability": "public", "duration": 12},
    )
    preview = {
        "summary": "Possible cuts.",
        "topics": ["Rates"],
        "jumps": [{"seconds": 3, "label": "Forecast"}],
    }
    brief = {
        "summary": "A cut is conditional.",
        "topics": ["Rates"],
        "findings": [
            {
                "category": "Conclusion",
                "text": "There is no guarantee.",
                "citations": [{"segment": 1, "quote": "may cut"}],
            }
        ],
    }

    def handler(request):
        schema = json.loads(request.content)["response_format"]["json_schema"]["name"]
        content = json.dumps({"Preview": preview, "Brief": brief}[schema])
        return httpx.Response(
            200,
            json={
                "usage": {"cost": 0.005},
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            },
        )

    with browser(store, handler) as client:
        client.post("/create", data={"url": url})
    with browser(store, handler) as client:
        assert "Video preview" in client.get("/brief/1").text
        client.post("/brief/1/status", data={"status": "Saved for later"})
        client.post("/create", data={"url": "https://youtu.be/abcdefghijk", "text": "We may cut."})
    with browser(store, closed) as client:
        page = client.get("/brief/1").text
        assert "Video preview" not in page and "There is no guarantee." in page
        assert len(store.list("", "", "")) == 1
        assert store.get(1)["status"] == "Saved for later"
        assert (
            "Invalid library entry"
            in client.post("/create", data={"text": "Hi", "existing": "bad"}).text
        )
