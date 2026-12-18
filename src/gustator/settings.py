import os
import tomllib
from pathlib import Path

from pydantic import Field, PositiveFloat, PositiveInt, model_validator

from .domain import Record, Text

CONFIG_PATH = Path(__file__).with_name("config.toml")
DATA_DIR = Path.home() / ".gustator"
KEY_NAME = "OPENROUTER_API_KEY"
HOST = "127.0.0.1"
MULTIPART_LIMIT = 25_000_000


class Settings(Record):
    analysis_model: Text
    preview_model: Text
    transcription_model: Text
    target_words: PositiveInt
    max_words: PositiveInt
    max_download_bytes: PositiveInt
    max_media_seconds: PositiveInt
    max_preview_seconds: PositiveInt
    audio_chunk_seconds: PositiveInt
    max_audio_chunk_bytes: PositiveInt = Field(lt=MULTIPART_LIMIT)
    timeout_seconds: PositiveInt
    max_redirects: PositiveInt
    max_text_chars: PositiveInt
    max_sections: PositiveInt
    max_output_tokens: PositiveInt
    max_job_usd: PositiveFloat
    max_preview_usd: PositiveFloat
    max_input_per_million: PositiveFloat
    max_output_per_million: PositiveFloat
    max_transcription_per_hour: PositiveFloat
    port: PositiveInt = Field(le=65535)

    @model_validator(mode="after")
    def limits(self):
        if self.target_words > self.max_words:
            raise ValueError("The target must not exceed the maximum word count.")
        if self.max_preview_usd > self.max_job_usd:
            raise ValueError("The preview budget must fit the job budget.")
        if self.audio_chunk_seconds > self.max_media_seconds:
            raise ValueError("Audio chunks must fit the media limit.")
        if self.max_preview_seconds > self.max_media_seconds:
            raise ValueError("Preview duration must fit the media limit.")
        return self

    def with_length(self, target: int, maximum: int) -> "Settings":
        return Settings(**(self.model_dump() | {"target_words": target, "max_words": maximum}))


def load_settings() -> Settings:
    path = Path(os.environ["GUSTATOR_CONFIG"]) if "GUSTATOR_CONFIG" in os.environ else CONFIG_PATH
    with path.open("rb") as file:
        return Settings.model_validate(tomllib.load(file))
