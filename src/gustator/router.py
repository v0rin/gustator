"""Only this boundary talks to OpenRouter. No agent tools, model fallback or paid retries."""

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from pydantic import ValidationError

from .domain import GustatorError, Record, Segment
from .settings import Settings
from .timing import speech_start, timestamp

API = "https://openrouter.ai/api/v1/"
MILLION = 1_000_000
VIDEO_TOKENS_PER_SECOND = 310  # Conservative static, high-resolution estimate, not a bill.
SECONDS_PER_HOUR = 3600
AI_STUDIO = "google-ai-studio"
SCHEMA_ERROR = "OpenRouter returned an invalid or incomplete result. No automatic retry was made."
TOO_EXPENSIVE = "This request exceeds the configured spending limit. Supply a shorter source."


@dataclass(frozen=True)
class Completion[T: Record]:
    model: type[T]
    schema: dict
    instruction: str
    data: str
    video: tuple[str, float] | None


class Router:
    def __init__(
        self, client: httpx.Client, settings: Settings, record_cost: Callable[[float], None]
    ):
        self.client = client
        self.settings = settings
        self.record_cost = record_cost
        self.cost = 0.0
        self.speech_providers: list[str] | None = None

    def _request(self, method: str, endpoint: str, **kwargs) -> dict:
        try:
            response = self.client.request(method, API + endpoint, **kwargs)
            response.raise_for_status()
            result = response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 402, 403):
                raise GustatorError(
                    "Check OpenRouter credentials, credit and access settings."
                ) from exc
            raise GustatorError(
                f"OpenRouter declined the request (HTTP {status}). Check model, privacy and price limits."
            ) from exc
        except httpx.HTTPError as exc:
            raise GustatorError(
                "OpenRouter connection failed. Check usage before retrying."
            ) from exc
        except ValueError as exc:
            raise GustatorError(SCHEMA_ERROR) from exc
        if not isinstance(result, dict) or "error" in result:
            raise GustatorError(SCHEMA_ERROR)
        if method == "POST":
            try:
                amount = float(result["usage"]["cost"])
                if not 0 <= amount < float("inf"):
                    raise ValueError
            except (TypeError, KeyError, ValueError) as exc:
                raise GustatorError("OpenRouter did not report a valid cost. Check usage.") from exc
            self.cost += amount
            self.record_cost(self.cost)
        return result

    def _prepare(self, request: Completion) -> tuple[dict, float]:
        cfg = self.settings
        provider = {
            "require_parameters": True,
            "allow_fallbacks": False,
            "max_price": {
                "prompt": cfg.max_input_per_million,
                "completion": cfg.max_output_per_million,
                "request": 0,
            },
        }
        payload = {
            "model": cfg.preview_model if request.video else cfg.analysis_model,
            "messages": [
                {"role": "system", "content": request.instruction},
                {"role": "user", "content": request.data},
            ],
            "max_tokens": cfg.max_output_tokens,
            "provider": provider,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": request.model.__name__,
                    "strict": True,
                    "schema": request.schema,
                },
            },
        }
        video_tokens = 0
        if request.video is not None:
            url, duration = request.video
            if not 0 < duration <= cfg.max_preview_seconds:
                raise GustatorError("Video outside preview duration limits. Supply a transcript.")
            provider["only"] = [AI_STUDIO]
            payload["messages"][1]["content"] = [
                {"type": "text", "text": request.data},
                {"type": "video_url", "video_url": {"url": url}},
            ]
            video_tokens = duration * VIDEO_TOKENS_PER_SECOND
        # Budget before calling, including the full allowed output (also covers reasoning).
        estimate = (
            (len(json.dumps(payload, ensure_ascii=False).encode()) + video_tokens)
            * cfg.max_input_per_million
            + cfg.max_output_tokens * cfg.max_output_per_million
        ) / MILLION
        if request.video and estimate > cfg.max_preview_usd:
            raise GustatorError(TOO_EXPENSIVE)
        return payload, estimate

    def preflight(self, requests: list[Completion], reserved_input_bytes: int):
        estimate = sum(self._prepare(request)[1] for request in requests)
        estimate += reserved_input_bytes * self.settings.max_input_per_million / MILLION
        if self.cost + estimate > self.settings.max_job_usd:
            raise GustatorError(TOO_EXPENSIVE)

    def generate[T: Record](self, request: Completion[T]) -> T:
        payload, estimate = self._prepare(request)
        if self.cost + estimate > self.settings.max_job_usd:
            raise GustatorError(TOO_EXPENSIVE)
        result = self._request("POST", "chat/completions", json=payload)
        try:
            choice = result["choices"][0]
            if choice["finish_reason"] != "stop":
                raise GustatorError(SCHEMA_ERROR)
            return request.model.model_validate_json(choice["message"]["content"])
        except (KeyError, IndexError, TypeError, ValidationError) as exc:
            raise GustatorError(SCHEMA_ERROR) from exc

    def _speech_routes(self) -> list[str]:
        cfg = self.settings
        result = self._request("GET", f"models/{cfg.transcription_model}/endpoints")
        try:
            providers = [
                endpoint["tag"]
                for endpoint in result["data"]["endpoints"]
                if 0
                < float(endpoint["pricing"]["prompt"]) * SECONDS_PER_HOUR
                <= cfg.max_transcription_per_hour
                and float(endpoint["pricing"]["completion"]) == 0
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise GustatorError(SCHEMA_ERROR) from exc
        if not providers:
            raise GustatorError("No transcription provider within the per-hour limit.")
        return providers

    def transcribe(self, audio: bytes, duration: float) -> list[Segment]:
        cfg = self.settings
        if len(audio) > cfg.max_audio_chunk_bytes or not 0 < duration <= cfg.max_media_seconds:
            raise GustatorError("Audio outside configured transcription limits.")
        if (
            self.cost + duration * cfg.max_transcription_per_hour / SECONDS_PER_HOUR
            > cfg.max_job_usd
        ):
            raise GustatorError(TOO_EXPENSIVE)
        if self.speech_providers is None:
            self.speech_providers = self._speech_routes()
        # JSON supports structured provider preferences in addition to timestamps.
        result = self._request(
            "POST",
            "audio/transcriptions",
            json={
                "model": cfg.transcription_model,
                "input_audio": {"data": base64.b64encode(audio).decode("ascii"), "format": "mp3"},
                "response_format": "verbose_json",
                "timestamp_granularities": ["segment"],
                "provider": {"only": self.speech_providers, "allow_fallbacks": False},
            },
        )
        try:
            parts = []
            for entry in result["segments"]:
                text = entry["text"].strip()
                if not text:
                    continue
                start = speech_start(float(entry["start"]), duration)
                parts.append(
                    Segment(
                        text=text,
                        origin="speech",
                        start=start,
                        location=timestamp(start),
                        speaker=None,
                    )
                )
            if not parts and result["text"].strip():
                raise GustatorError("No timestamps returned. Supply a timed transcript.")
            return parts
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise GustatorError(SCHEMA_ERROR) from exc
