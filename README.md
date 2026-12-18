# Gustator

Gustator is a local Python web app. Paste a link, text, or file and it stores a short, source-backed brief in a private library. The brief is meant to help you decide whether to read, watch, or listen to the original. Product behavior is in [docs/product-spec.md](docs/product-spec.md). Architecture is in [docs/technical-design.md](docs/technical-design.md).

## Setup

From the project folder:

```bash
conda env create -f environment.yml
conda activate gustator
```

`environment.yml` creates a Conda environment named `gustator` with Python 3.12, FFmpeg (including `ffprobe`), and an editable install of this project. Python dependencies live in `pyproject.toml`.

## Run

Stay in the project folder with the environment active:

```bash
gustator
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The process listens on loopback only.

On first launch Gustator creates `~/.gustator/library.sqlite3` and installs three original offline example briefs. You can open, search, and inspect those examples with no API key and no network. They are labeled as examples and are not real publications.

## OpenRouter key

Creating a new brief needs an OpenRouter key. Offline examples do not.

- Enter the key in **Settings**. It stays in memory until the app stops. **Disconnect** clears it.
- Or set `OPENROUTER_API_KEY` in the environment before starting Gustator.

The key is not written to the library. Usage is billed to that key.

Word limits can also be changed in Settings. Defaults are a 300-word target and a 600-word maximum, excluding expandable excerpts. Model names, spending caps, and other limits are in `src/gustator/config.toml`. Point `GUSTATOR_CONFIG` at another TOML file to override that path, then restart.

Shipped defaults:

- `analysis_model`: `google/gemini-4-hydrogen` for text and transcript briefs. A cheaper tested alternative is `deepseek/deepseek-v4.1-flash-1214`. Change just this setting to switch models for new briefs.
- `preview_model`: `google/gemini-4-hydrogen` for YouTube videos that have no usable transcript. Preview calls go through Google AI Studio and stay separately configurable from text analysis.
- `transcription_model`: `openai/whisper-large-v3-turbo`.

The default estimated limits are $1 per job and $0.50 per preview. These are preflight estimates, not guaranteed billing caps. Use an OpenRouter key with its own spending limit. Gustator does not retry paid calls automatically.

## Use

Paste a public link, paste text, or upload one file (`.txt`, `.md`, `.pdf`, `.srt`, `.vtt`, audio, or video). For an X post, you can paste the full post and attach a speaker-labeled transcript to compare the post with the clip.

For a comparison, enter the X URL, open **Compare an X post with its clip**, paste the original post there and supply a complete timed transcript via **Paste text** or **Upload file**. Use an explicit speaker label such as `<v Chair>` in WebVTT or `>> Chair:` in SRT. A colon alone is ambiguous and does not establish a speaker. If you supply only a timed transcript, Gustator tries X oEmbed for the post text. oEmbed does **not** provide the transcript or a whole thread.

The library search covers titles, creators, topics, and brief text. Filter by format and by your own status: Unreviewed, Saved for later, In progress, Finished, or Dismissed. Opening a brief does not change that status.

Search and filters appear in the local URL, so you can bookmark a view or return to it with **Library** or browser Back. These terms can appear in your browser history. A bookmark only works with the same local library.

Three labels stay separate:

- **Status** is the reading state you set.
- **Coverage** is how much of the source was analyzed: full, partial, or video preview.
- **Processing** is the job state: Queued, Capturing, Transcribing, Analyzing, Ready, Needs input, Choose episode, or Interrupted.

A YouTube preview has a synopsis and approximate jump points. It has no quotes and no framing checks. Supply a transcript or media file to upgrade that library item.

## Remove the examples

On the library page, use **Remove examples**. That deletes only the offline samples.

## Privacy and limitations

The library stays on this computer in an unencrypted SQLite file. Analysis sends the selected text, audio, or public YouTube URL to OpenRouter and its providers. Local storage is not offline inference. Removing the last entry using a speech chunk also removes its cached transcript. This is ordinary database deletion, not a secure erase.

Gustator analyzes only the supplied source. It does not fact-check, score truth, infer motives, or recommend consume or skip. A cited study is treated as cited, not verified.

If a link is inaccessible or no usable content is available, Gustator explains why and does not brief from the title or description alone. Partial coverage is labeled, and conclusions stay limited to the analyzed material. Transcript-only analysis cannot judge an unseen chart, demonstration, or edit.

Automatic captions and Whisper transcripts can mishear names, negations, numbers, and forecasts. When that machine speech is present, framing and post-versus-clip discrepancy checks stay off. Verify wording against the audio.

Capture is best-effort for public pages, PDFs, podcast feeds, YouTube, and single X posts. Private, live, age-restricted, or login-walled sources need pasted text or a file. Interrupted jobs are marked Interrupted and are not retried automatically; check OpenRouter usage before resubmitting.

## Tests

From the project folder, with the environment active:

```bash
pip install -e ".[test]"
pytest
ruff check src tests
```

These tests are offline. They mock OpenRouter and do not need a key.
