# Transcript Evidence

Use this reference when an ingest source contains transcribed speech, including speaker-labeled call or meeting transcripts, interview or podcast transcripts, YouTube or video transcripts, timestamped subtitles, or conversation notes that attribute statements to named people. The trigger is transcript-like evidence, not the page's `source_type`.

## Purpose

Prevent unsupported speaker attribution, timestamp drift, interaction reversal, and false independence claims when converting transcribed speech into source or compiled pages.

## Required Checks

Before authoring a claim that depends on who spoke, exact wording, timing, sequence, or interaction direction:

1. **Verify against the raw artifact.** Open the raw transcript or faithful transcript text. A source-page summary alone is insufficient for an exact quote, named-speaker attribution, timestamp, or interaction claim.
2. **Verify speaker identity.** Confirm the named speaker delivered the relevant words. Do not infer the speaker from participant order, meeting attendance, nearby dialogue, a host field, or another person's notes.
3. **Verify wording.** Quotation marks require verbatim text. A compressed or cleaned-up statement must be presented as a paraphrase.
4. **Verify location.** When the source provides timestamps, cite the timestamp for the specific supporting statement, not the beginning of the surrounding topic or a nearby anecdote.
5. **Preserve missing precision.** If the transcript has no reliable timestamp or speaker label, do not invent one. Preserve the ambiguity or omit the attribution.
6. **Verify interaction direction.** Distinguish accurately among:
   - A participant raising a concern
   - Another participant proactively disclosing a limitation
   - A participant correcting someone else
   - A participant confirming a statement
   - The author inferring a takeaway
7. **Separate attendance from authorship.** Being present on a call does not make someone the author of its notes or the speaker of its claims.
8. **Count independent evidence honestly.** Distinguish the number of source artifacts, conversations, distinct speakers, and repeated statements by the same speaker. Do not describe three conversations with one recurring speaker as three independent voices.
9. **Preserve source uncertainty.** If speaker diarization, transcription, or timestamping appears unreliable, state that limitation and lower the claim's precision.

## Citation Patterns

Prefer a timestamp outside the source tag:

```markdown
At 12:34, the speaker described the process as requiring manual review (source: [[source-page]]).
```

```markdown
Jane described the limitation as affecting exported reports (12:34; source: [[source-page]]).
```

```markdown
Inference: The concern recurred across three conversations involving two distinct speakers (sources: [[source-a]], [[source-b]], [[source-c]]).
```

Evidence sampling accepts single and plural source tags, timestamps inside the tag in MM:SS or H:MM:SS form, and multiple tags on one line. It samples citation-bearing authored lines, excluding code examples and generated backlinks. Malformed explicit tags report a path and line for repair. This does not cover every natural-language attribution.

Avoid:

```markdown
Jane said the process never works.
```

when the raw transcript only shows another participant describing one failure.

Avoid:

```markdown
Three independent customers confirmed the issue.
```

when the evidence is three calls involving one recurring speaker or one repeated account.

## Completion Checklist

Before landing a transcript-dependent claim:

- Speaker confirmed
- Supporting passage confirmed
- Timestamp confirmed when available
- Quote is verbatim or rendered as paraphrase
- Interaction direction preserved
- Independence count stated accurately
- Ambiguity retained when the transcript cannot resolve it
- Citation points to the correct source page
