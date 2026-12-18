# Gustator product specification

Give me enough of the argument to decide whether to read, watch, or listen, and a direct way to inspect the passages that matter. Leave the decision to me.

## Core experience

1. **Paste a link.** Identify the title, author or speakers, publication date, format, and duration when available.
2. **Scan the brief.** Show a short abstract, main topics, central conclusion or disagreement, and any material limits on what was analyzed. Keep the reasoning and excerpts available without forcing a long read.
3. **Inspect the original.** Each central claim, conclusion, and framing observation points to a passage or timestamp with surrounding context. Open the original at that point where supported.
4. **Keep or dismiss.** Save briefs in a private library. Search titles, creators, topics, and brief text; filter by format and status. Set Unreviewed, Saved for later, In progress, Finished, or Dismissed manually. Reading a brief never marks the original as finished.

## Status, coverage, and processing

These are separate:

- **Status** is the user’s reading state. Only the user changes it.
- **Coverage** describes the analyzed source: full, partial, or video preview.
- **Processing** describes the job: queued, capturing, transcribing, analyzing, ready, needs input, choose episode, or interrupted.

A ready brief can still have partial coverage. A preview is ready to read and still lacks a transcript.

## What a brief must preserve

- **Argument.** For each central claim, show who made it, what support they offered, how they reached the conclusion, and which qualifications change its meaning. Preserve disagreement. Do not invent a thesis for descriptive material.
- **Evidence.** Distinguish data shown, research cited, anecdotes, and unsupported assertions. A cited study is not a verified study. A passage must support the actual claim beside it, not merely mention the topic.
- **Open questions.** Separate questions the source explicitly leaves open from questions Gustator raises about gaps in the reasoning. Label the latter as analysis.
- **Framing.** Identify the interpretation the audience is being steered toward. For each warning, show the exact excerpt, location, rhetorical technique, and plausible effect. Check who said it and whether they endorsed, quoted, or challenged it. Allow zero warnings.
- **Post versus clip.** When an X post attributes a claim to someone in its video, compare the post with the speaker’s actual words in context. Show material differences, such as turning a conditional forecast into a certainty, with the post excerpt and a timestamped transcript excerpt. Do not infer intent or treat the poster’s own opinion as a misquote.

## Example: a financial commentary

> “Four of the last five rallies followed rate cuts. Only a fool would stay out now.”

- **Claim:** The speaker argues for buying now, using a historical pattern.
- **Reasoning gap:** The speaker counts rallies preceded by cuts. The investment argument needs the share of cuts followed by rallies. The excerpt does not give that denominator.
- **Framing:** “Only a fool” uses ridicule to discredit caution without adding evidence. This observation says nothing about whether the trade will work.

## Boundaries and failure cases

- Analyze only the supplied source. No outside fact-checking, presumed motives, ideological labels, truth scores, personalized novelty estimates, or consume/skip recommendations. A missing premise is fair to flag; deliberate suppression is not established by absence.
- Use article text or obtain a transcript, transcribing accessible speech when needed. Label transcript origin and coverage. Transcript-only analysis cannot assess an unseen chart, demonstration, or edit. Do not treat uncertain wording as grounds for a warning.
- Automatic captions and machine transcripts can mishear names, negations, numbers, and forecasts. When that machine speech is part of the source, suppress framing and post-versus-clip discrepancy judgments. Ask the user to verify wording against the audio.
- A YouTube preview, used only when no usable transcript exists, may give a short synopsis and approximate jump points. It must not quote, flag framing, or compare an X post with a clip. A supplied transcript or media file upgrades the same library item.
- Clearly identify partial coverage and limit conclusions to the analyzed material. If the link is inaccessible or no usable content is available, explain why and produce no brief from the title or description alone.

## Acceptance criteria

- On representative articles, interviews, and videos, the user can inspect the support for each main conclusion and recover the author’s material caveats.
- Reversing a viewpoint while keeping the same rhetorical device yields the same scrutiny. Quoting a slogan to rebut it does not count as endorsing it.
- Flag “She guarantees a cut” versus “We might cut if inflation falls.” Do not flag a faithful paraphrase or report a mismatch when either side is unavailable, including when the clip evidence is automatic captions or machine speech.
- A partial transcript cannot pass as full coverage. A saved brief is retrievable by topic, with its original link and user-set status intact.
- Status, coverage, and processing remain independently visible. Opening a brief does not change status.
