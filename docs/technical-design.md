# Gustator technical design

Local single-user web app. Paste a link, grasp the thesis from the brief, and open evidence only when useful. Companion to [product-spec.md](product-spec.md).

## Brief contract

Word limits are editable. Defaults: 300-word target, 600-word hard cap, counting summary, topics, and finding or jump labels. Expandable source excerpts are excluded. Enforce `0 < target_words <= max_words` and count words locally. Reject over-limit output rather than cutting a caveat. Never pad short material.

A grounded brief leads with the thesis or disagreement, strongest support, and material caveat. Coverage stays visible. Findings cover topics, reasoning, attributed conclusions, open questions, and quoted framing evidence. No verdict, external fact-check, or inferred motives.

Two validated outputs:

- **Brief:** summary, topics, and cited findings. Every quote is a contiguous slice of a stored segment.
- **Preview:** summary, topics, and approximate jump points for a public YouTube video with no usable transcript. No quotes, framing, or discrepancy findings.

Finding categories: Argument, Conclusion, Open question, Analysis, Framing, Discrepancy.

## Local application

- `src/gustator/web.py`: FastAPI on `127.0.0.1`, Jinja templates, HTMX. No separate frontend build or hosted service. Trusted-host and same-origin checks keep the UI local.
- `src/gustator/store.py`: SQLite with FTS5. Source snapshots, briefs, processing state, and manual status are stored separately. Transcripts are cached by transcription model and audio hash until the last referencing library entry is removed.
- `src/gustator/jobs.py`: one in-process worker. Queue capacity is four. Interrupted active jobs become Interrupted on startup and are not rebilled automatically.
- `src/gustator/settings.py`: typed configuration from `src/gustator/config.toml`, or from `GUSTATOR_CONFIG`. The OpenRouter key stays server-side, from `OPENROUTER_API_KEY` or Settings memory.
- Library path: `~/.gustator`.

Setup is `environment.yml`: Conda env `gustator`, Python 3.12, FFmpeg, editable install from `pyproject.toml` (`yt-dlp[default,deno]` included). Launch with `gustator` from the project folder after `conda activate gustator`. No database server or local GPU.

## Models

| Setting | Default | Use |
| --- | --- | --- |
| `analysis_model` | `google/gemini-4-hydrogen` | Text and transcript briefs. Tested alternative: `deepseek/deepseek-v4.1-flash-1214`. |
| `preview_model` | `google/gemini-4-hydrogen` | YouTube preview only. Calls are pinned to Google AI Studio. |
| `transcription_model` | `openai/whisper-large-v3-turbo` | Speech when captions are missing. |

Preview stays separately configurable from text analysis. Structured JSON schema output, no tools, no web search, no provider fallback, no automatic paid retry. Price and job caps are checked before the call. Preview has its own duration and spend caps. Actual cost is recorded from the provider response.

## Source capture

Each adapter in `src/gustator/sources/` returns segments with origin, location, optional timestamp, and optional speaker. Public HTTP(S) only: no credentials in the URL, no private or multicast addresses, redirects revalidated, download size limited. Embedded content is not executed. FFmpeg reads a seekable descriptor only.

- **Articles and PDFs:** Trafilatura for article bodies; pypdf for page text. Missing pages, figures, and scans are disclosed. Failed extraction asks for text or a file.
- **Podcasts:** Resolve one episode, or ask the user to choose from RSS. Prefer the publisher transcript. Otherwise transcribe accessible audio and restore absolute timestamps. A declared transcript that cannot be read does not fall through to paid audio.
- **YouTube and X video:** yt-dlp metadata only, public items. Prefer original-language creator captions, then original-language auto-captions. Try accessible audio if no captions are usable or detected gaps total more than 10% of a known duration. Keep smaller gaps or unknown coverage labeled partial without buying transcription. After a transcription attempt, do not switch to preview. Ignore blank speech cues and bound MP3 padding to the last decoded sample; reject larger timestamp errors.
- **X post text:** oEmbed for one post, scripts omitted. Post text stays separate from speakers in the attached clip. A plain paste is a post or thread; pasted VTT/SRT is clip speech. Require explicit speaker markup (`<v Chair>` or `>> Chair:`); never infer a speaker from a colon alone.
- **YouTube without a usable transcript:** labeled preview through `preview_model` on Google AI Studio. If that path is blocked, request input rather than weakening provider limits.
- **Manual input:** pasted text, UTF-8 files, SRT/VTT, PDF, audio, or video. Supplying text or a file for a URL that already has a preview upgrades that library item.

Coverage values: `full`, `partial`, `preview`. Full means no detected loss from the supplied material, not proof that a publisher provided everything. Timed text is checked for gaps and, where known, against media duration. The tolerance is 5% of duration, bounded to 3–30 seconds. With unknown duration only gaps above 30 seconds can be detected; remote video captions of unknown extent stay partial. A gap can be silence. Manual transcripts are user-supplied evidence, not independently authenticated. For print sources, estimated reading time uses 238 words per minute.

## Analysis and validation

`src/gustator/analysis.py` sends one structured request when the source fits. Oversized inputs are split into sections; the model selects original segment IDs; synthesis uses those segments. Before any selection call, estimate all sections and reserve space for the largest allowed synthesis, counting prior job charges. This conservative estimate can reject a job that would turn out cheaper. Per-call checks still apply. No silent truncation.

Local checks: schema, word count, segment IDs, and quote match after whitespace normalization. Quotes are rendered from stored text. A matching quote proves wording, not interpretation.

Machine speech origins are `speech` and `auto-caption`. If any segment has those origins:

- `allow_framing` is false
- Framing findings are rejected
- Discrepancy is not allowed from that evidence
- The brief notes that wording, names, and numbers need checking against the audio

Discrepancy also requires an X source, full coverage, a post excerpt, and a speaker-labeled timed caption or supplied transcript. Auto-captions and Whisper segments do not qualify. If either side is uncertain, show the coverage limit and describe post and clip separately. The response schema excludes disabled findings based on the actual evidence sent for synthesis. Local validation checks them again on the cited passages.

Cache key: schema and prompt version, the model used for that coverage, text-size limit, word limits, and the source snapshot. Changing length can reuse cached speech. Identical source, model, and limits reuse a stored brief.

## Library behavior

Search matches title, author, and brief text. Filters: kind and status. Status values: Unreviewed, Saved for later, In progress, Finished, Dismissed. Processing states: Queued, Capturing, Transcribing, Analyzing, Ready, Needs input, Choose episode, Interrupted.

First launch with no library installs three original offline examples. They need no key. **Remove examples** deletes only those rows.

## Tests

`tests/` covers attribution, quote grounding, word limits, preview shape and Google AI Studio pinning, machine-speech warning rejection, caption precedence, PDF page coverage, podcast transcript preference, public-URL rejection, interrupted jobs, search, status, cache reuse, and the offline example library. OpenRouter is mocked. No live paid checks are in the default suite.

```bash
pip install -e ".[test]"
pytest
ruff check src tests
```
