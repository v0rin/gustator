import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import BoundedSemaphore
from time import monotonic

import httpx

from .analysis import MACHINE_SPEECH, analyze, cache_key
from .domain import ChooseEpisode, GustatorError, Segment, Submission
from .router import Router
from .settings import Settings
from .sources import capture
from .store import Store

LOG = logging.getLogger(__name__)
QUEUE_LIMIT = 4
TITLE_LIMIT = 100
MACHINE_NOTE = (
    "Machine transcript: verify wording, names and numbers against the audio. "
    "Framing and discrepancy checks are off."
)
UNEXPECTED = "Processing failed unexpectedly. Check the local console before retrying."


class Jobs:
    def __init__(
        self, store: Store, pool: ThreadPoolExecutor, transport: httpx.BaseTransport | None
    ):
        self.store = store
        self.pool = pool
        self.transport = transport
        self.capacity = BoundedSemaphore(QUEUE_LIMIT)

    def enqueue(
        self,
        cfg: Settings,
        token: str,
        source: Submission,
        upload: bytes | None,
        existing: int | None,
    ) -> int:
        if not token:
            raise GustatorError("Connect OpenRouter in Settings before creating a brief.")
        if not self.capacity.acquire(blocking=False):
            raise GustatorError("The local queue is full. Wait for a brief to finish.")
        try:
            title = source.file_name or source.url or source.text or source.post
            key = self.store.reserve(title[:TITLE_LIMIT], source.url, existing)
            job = self.pool.submit(self.run, key, cfg, token, source, upload)
            job.add_done_callback(lambda _: self.capacity.release())
            return key
        except Exception:
            self.capacity.release()
            raise

    def _transcribe(self, key: int, router: Router, chunk: bytes, duration: float) -> list[Segment]:
        self.store.progress(key, "Transcribing")
        digest = hashlib.sha256(router.settings.transcription_model.encode() + chunk).hexdigest()
        cached = self.store.speech(key, digest)
        if cached is not None:
            return cached
        parts = router.transcribe(chunk, duration)
        self.store.save_speech(key, digest, parts)
        return parts

    def run(
        self, key: int, cfg: Settings, token: str, submission: Submission, upload: bytes | None
    ):
        start = monotonic()
        try:
            self.store.progress(key, "Capturing")
            with httpx.Client(
                headers={"Authorization": f"Bearer {token}"},
                timeout=cfg.timeout_seconds,
                transport=self.transport,
                trust_env=False,
            ) as client:
                router = Router(client, cfg, partial(self.store.cost, key))
                source = capture(submission, upload, cfg, partial(self._transcribe, key, router))
                if any(s.origin in MACHINE_SPEECH for s in source.segments):
                    source = source.model_copy(update={"notes": [MACHINE_NOTE, *source.notes]})
                self.store.progress(key, "Analyzing")
                fingerprint = cache_key(source, cfg)
                hit = self.store.cached(fingerprint)
                brief = hit["brief"] if hit else analyze(source, router)
                self.store.complete(
                    key,
                    source,
                    brief,
                    fingerprint,
                    cfg.preview_model if source.coverage == "preview" else cfg.analysis_model,
                    monotonic() - start,
                )
        except ChooseEpisode as exc:
            self.store.fail(key, str(exc), exc.episodes)
        except GustatorError as exc:
            self.store.fail(key, str(exc), [])
        except Exception as exc:
            # Provider and extractor errors can contain secrets. Log the class, not raw messages.
            LOG.error("Job %s failed: %s", key, type(exc).__name__)
            self.store.fail(key, UNEXPECTED, [])
