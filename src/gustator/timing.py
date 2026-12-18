"""Source timestamps use decoded PCM time, never padded MP3 chunk duration."""

from .domain import GustatorError

SAMPLE_RATE = 16_000
MP3_FRAME_SAMPLES = 576  # MPEG-2 Layer III at 16 kHz
# Streamed LAME output includes encoder delay, end padding and a rounded final frame.
MAX_PADDING_SECONDS = 3 * MP3_FRAME_SAMPLES / SAMPLE_RATE


def speech_start(start: float | None, duration: float) -> float:
    if start is None or not 0 <= start <= duration + MAX_PADDING_SECONDS:
        raise GustatorError("Invalid speech timestamps. Supply a timed transcript.")
    return min(start, max(0.0, duration - 1 / SAMPLE_RATE))


def timestamp(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"
