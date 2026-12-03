# Transcript Data Contract

The public transcript format shared by the Python audio processor, the future translation engine, the Cloudflare API and the React frontend.

> **Status:** schema version **1.0.0**, implemented in Python (Step 3.5A). There are no TypeScript consumers yet, and CI does not yet run the Python tests. Translations are reserved in the format but not produced.

| Artifact | Location |
| --- | --- |
| Canonical JSON Schema (Draft 2020-12) | [packages/shared/schemas/transcript.v1.schema.json](../../packages/shared/schemas/transcript.v1.schema.json) |
| Synthetic example documents | [packages/shared/schemas/examples/](../../packages/shared/schemas/examples/) |
| Python implementation | `tools/audio-processor/src/audio_processor/public_transcript.py` |
| Contract tests | `tools/audio-processor/tests/test_transcript_contract.py`, `test_public_transcript.py` |
| Related | [Transcription engine](transcription-engine.md), timestamp policy in [section 8](transcription-engine.md#8-timestamp-validation-and-normalization) |

## 1. Source of truth

The **hand-maintained JSON Schema is the single source of truth.** It is not generated from Pydantic, because:

- the contract must be readable and reviewable independently of Python, by TypeScript, the API and people;
- a generated schema changes shape with Pydantic versions (`anyOf` wrappers, `$defs` names, titles), which would turn library upgrades into contract changes;
- schema versioning is a deliberate decision, not a side effect of editing Python code.

The Python models in `public_transcript.py` implement the contract and add the relational invariants JSON Schema cannot express (section 6). Automated tests prevent silent divergence:

| Test | Guarantees |
| --- | --- |
| Schema self-check | The schema is valid Draft 2020-12 |
| Structural parity | Every schema object and its Pydantic model have identical property sets and identical required sets |
| Closed objects | Every schema object has `additionalProperties: false`; every model forbids extra fields and is immutable |
| Pattern parity | Version, UUID, language, backend, model and revision patterns are byte-identical in both |
| Limit parity | Relational limits documented in the schema's `$comment` equal the Python constants |
| Example corpus | Every shared example is accepted by both, and is byte-identical to the canonical serializer's output |
| Invalid corpus | 33 schema-detectable violations are rejected by **both** a standards-compliant validator and Python. 10 relational violations are rejected by Python and, by design, accepted by the schema, which documents exactly what non-Python consumers must check themselves |

The validator used in tests is [`jsonschema`](https://pypi.org/project/jsonschema/) 4.26 (MIT), the reference Python implementation of Draft 2020-12. It is a **development-only** dependency together with its type stubs (`types-jsonschema`). The installed package and its runtime dependencies are unchanged.

## 2. Structure

```text
transcript (object, closed)
├── schema_version   string   "1.0.x"
├── transcript_id    string   lowercase canonical UUID
├── language         string   source language, BCP 47 ("da")
├── duration_ms      integer  ≥ 1, processed audio duration
├── transcription    object, closed
│   ├── backend         string          e.g. "mlx-whisper"
│   ├── model           string          e.g. "mlx-community/whisper-small-mlx" (never a path)
│   └── model_revision  string | null   e.g. a commit hash
└── segments         array of segment (may be empty)
    segment (object, closed)
    ├── id            integer ≥ 0, equal to the array position
    ├── start_ms      integer ≥ 0
    ├── end_ms        integer ≥ 0
    ├── text          string (may be empty or non-speech, e.g. "♪", when words is empty)
    ├── words         array of word (empty only for non-speech segments)
    │   word (object, closed)
    │   ├── text          string, non-empty
    │   ├── start_ms      integer ≥ 0
    │   ├── end_ms        integer ≥ 0
    │   └── probability   number in [0, 1] | null
    └── translations  object: language code → { "text": non-empty string } (empty in 1.0)
```

**Every property is required. "Optional" values are expressed as `null`** (`model_revision`, `probability`), so consumers never have to distinguish a missing key from a null value. All objects are **closed**: unknown properties make a document invalid. JSON property names are `snake_case`.

### Example

A synthetic document, compacted for readability; it has the same content as the shared example `transcript.v1.with-translations.json`. Real output has the same shape:

```json
{
  "duration_ms": 2000,
  "language": "da",
  "schema_version": "1.0.0",
  "segments": [
    {
      "end_ms": 1800,
      "id": 0,
      "start_ms": 0,
      "text": "Hej verden.",
      "translations": {
        "de": { "text": "Hallo Welt." },
        "en": { "text": "Hello world." }
      },
      "words": [
        { "end_ms": 500, "probability": 0.97, "start_ms": 0, "text": "Hej" },
        { "end_ms": 1800, "probability": 0.9, "start_ms": 500, "text": "verden." }
      ]
    }
  ],
  "transcript_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "transcription": {
    "backend": "example-backend",
    "model": "example-model",
    "model_revision": null
  }
}
```

## 3. Field semantics

| Field | Meaning |
| --- | --- |
| `transcript_id` | Identifies the transcript. Callers may supply their own UUID (normalized to lowercase). Otherwise it is a UUID version 5 derived from the exported content, so exporting the same transcript again gives the same identifier. Identical content (for example two silent recordings of the same length) gives the same derived identifier; callers that need per-recording identity must supply one, for example from the lesson's audio content hash |
| `duration_ms` | Duration of the **processed** 16 kHz audio that the timestamps refer to |
| `transcription.model` | Repository ID, or `local:<directory name>` for a local model. Never a filesystem path |
| `transcription.model_revision` | Pinned revision for repository models; `null` when not applicable |
| `segment.id` | Sequential, equal to the array position. Whisper's internal segment numbers are not exported |
| `word.probability` | The recognition model's confidence for the word, or `null`. **It is not measured transcription accuracy.** Wrong words can have high probability and correct words low probability. It may be used to highlight words worth reviewing, never presented as correctness |
| `translations` | Reserved for the translation engine. Keys are target language codes, which must differ from `language`. Always present. Empty in output from `transcribe`; `translate` and `batch` fill `en` for every segment that contains speech ([ADR 0007](adr/0007-local-translation-and-guarded-batch.md)) |

## 4. Public contract versus internal details

| Stable public contract (schema 1.x) | Internal only (never exported) |
| --- | --- |
| Everything in section 2 | Raw (unnormalized) segments and Whisper segment numbers |
| | Decoding-window metrics: `avg_logprob`, `no_speech_probability`, `compression_ratio`, `temperature` |
| | Timestamp reports, normalization actions and the timestamp policy |
| | Source audio metadata (format, codec, sample rate), file names and paths |
| | Floating-point seconds |

**M2 resolved.** The decoding-window metrics describe a whole 30-second Whisper decoding window and repeat across its segments (measured in Step 3.3B). They are therefore not part of the contract and cannot be mistaken for per-sentence confidence. They remain available internally for diagnostics. A test asserts that no public model defines them.

## 5. Timestamp units and conversion

- **Units:** all times are **integer milliseconds** from the start of the processed audio.
- **Rounding policy:** each value in seconds is converted using its shortest round-tripping decimal form (Python `repr`), multiplied by 1000, and rounded **half up**. For example, `24.060000000000002` → `24060`, `1.0005` → `1001` (naive binary floating-point arithmetic would give 1000), and `0.0004999` → `0`.
- **Monotonic:** `a ≤ b` implies `ms(a) ≤ ms(b)`. Ordering, containment and duration limits are therefore preserved by conversion. An overlap of at most 50 ms in seconds stays at most 50 ms. Durations below 0.5 ms can become 0 ms (a zero-duration word, which is allowed).
- **Revalidation:** after conversion the complete document is validated again against all invariants. A violation fails the export; nothing is clamped or adjusted.

## 6. Validation rules

### Expressed by the JSON Schema

Types and closed objects; required properties; integer timestamps ≥ 0; `duration_ms` ≥ 1; probability in [0, 1] or `null`; non-empty word and translation text; UUID, language-code, version, backend, model and revision patterns.

### Relational invariants (not expressible in JSON Schema)

Every consumer **must** enforce these; the Python reader does:

1. `segments[i].id == i`. Duplicate or out-of-order identifiers are invalid.
2. `start_ms ≤ end_ms` for every segment and word.
3. Segments are ordered by `start_ms` (non-decreasing). Words are ordered by `start_ms` across the whole transcript.
4. A segment or word may overlap the previous one by **at most 50 ms**.
5. Every word lies within its segment: `segment.start_ms ≤ word.start_ms` and `word.end_ms ≤ segment.end_ms`.
6. Every `end_ms ≤ duration_ms + 500`.
7. A segment with no words must have text without letters or digits (non-speech).
8. Translation keys must differ from `language`.

The limits in rules 4 and 6 equal the default timestamp policy (0.05 s and 0.5 s). A producer may validate more strictly but never more loosely: a transcription accepted under a looser custom policy **fails export** instead of producing a document that violates the contract.

### Reading documents

Transcript files can be checked from the command line with `audio-processor validate FILE [--json]` ([CLI runbook](../runbooks/audio-processor-cli.md)). It uses the same Python reader, without a runtime JSON Schema dependency. The contract tests keep the reader and the canonical schema consistent.

The Python reader (`loads`) accepts only standard JSON: `NaN`, `Infinity` and `-Infinity` are rejected. It checks `schema_version` first, then all schema rules and relational invariants. It is stricter than plain JSON Schema in one respect: integer fields reject integral floats such as `1.0`, which JSON Schema treats as integers.

## 7. Playback contract for consumers

| Case | How consumers must handle it |
| --- | --- |
| Ordering | Segments and words are already in playback order. Consumers must not re-sort; a document out of order is invalid |
| Minor overlaps (≤ 50 ms) | Valid. The **most recently started** segment or word is the active one, so at most one word is highlighted at a time |
| Zero-duration words (`start_ms == end_ms`) | Valid. The word is active only at that instant. A player may keep it highlighted for a minimum display time when rendering, but must not change the data |
| Small audio-end overshoot (≤ 500 ms past `duration_ms`) | Valid. Playback ends at the end of the media; the timing is used as is |
| Empty transcript (`segments: []`) | Valid audio without recognised speech. Show "no speech", not an error |
| Non-speech segments (no words) | Display the text (for example "♪") for the segment's time range without word highlighting. Sentence repetition may still use the segment |
| Invalid documents | Reject them entirely. Never repair, clamp or partially display them |

**Fail-closed guarantee:** a transcript is exported only from `TranscriptionResult.playback_segments()`, which refuses results with unresolved timestamp errors, and is then revalidated. A document that passes validation therefore meets every playback invariant above. The public export cannot weaken the existing timestamp guarantees.

## 8. Export flow

```mermaid
flowchart LR
    result["TranscriptionResult<br/>internal, seconds"]
    playback["playback_segments()<br/>fails on timestamp errors"]
    convert["Convert<br/>seconds to ms, half up<br/>sequential ids<br/>split model and revision"]
    identify["transcript_id<br/>caller UUID or UUIDv5<br/>of canonical content"]
    validate["Validate<br/>schema rules and<br/>relational invariants"]
    json["dumps()<br/>sorted keys, UTF-8,<br/>no NaN or Infinity"]

    result --> playback --> convert --> identify --> validate --> json
```

```python
from audio_processor.public_transcript import dumps, export_transcript, loads

transcript = export_transcript(result)              # or export_transcript(result, transcript_id=lesson_uuid)
text = dumps(transcript)                            # deterministic JSON text
assert loads(text) == transcript                    # parse and fully validate
```

**Deterministic serialization:** keys are sorted, indentation is 2 spaces, text is UTF-8 without `\u` escaping of non-ASCII characters, there is a trailing newline, and `NaN` is never written. The same transcript always serializes to the same bytes.

## 9. Versioning and compatibility

The contract uses semantic versioning in `schema_version`.

| Change | Version bump | Examples |
| --- | --- | --- |
| Description, documentation or example fixes with no effect on validity | **Patch** (1.0.0 → 1.0.1) | Clarify a description |
| Additive and backward compatible: every valid 1.N document stays valid under 1.(N+1) | **Minor** (1.0 → 1.1) | A new optional-by-null property; new values for an open field |
| Anything that can make an existing valid document invalid, or changes meaning | **Major** (1.x → 2.0) | Remove or rename a property; change a unit or type; tighten a pattern or limit |

**Reader rules:**

- A reader implementing 1.N accepts documents 1.0 to 1.N, with any patch.
- It rejects newer minor versions and other major versions with a clear error (`UnsupportedSchemaVersionError` in Python). Because objects are closed, an older reader could not validate the new properties of a newer minor version, so it refuses the document instead of guessing.
- Consumers must therefore be upgraded **before** producers start writing a new minor version. In this monorepo, both are released together.

**Schema files:** each major version has its own file (`transcript.v1.schema.json`), and within a major version the file is updated in place with its pattern widened to accept the new minor versions. No migrations are defined yet; a migration is written only when an actual version 2 exists.

**Translations:** the `translations` map exists from 1.0.0. Since Milestone 1, `translate` and `batch` fill it with `en` translations, with no schema change. The translation model and revision are recorded in the lesson manifest, not in the transcript. Additional per-translation metadata (for example the translation model) would be added as a minor version with new properties on the translation object.

## 10. Sharing the contract across languages

- **Python:** the Pydantic models in `public_transcript.py`, with tests enforcing parity with the schema.
- **TypeScript and frontend (planned):** types generated from, or validated against, the same schema file in `packages/shared/schemas`. The relational invariants in section 6 must be implemented once in a shared TypeScript validator and tested with the shared examples.
- **Cloudflare API (planned):** validates uploaded transcripts against the schema and the relational invariants before storing them, and rejects unsupported versions.
- **CI (planned, Step 3.8):** the Python contract tests run on every pull request. Later, a schema-compatibility check compares a changed schema with the previous version and requires a matching version bump, and TypeScript tests validate the shared examples with the same schema.

## 11. Known limitations

- **No real consumers yet:** there is no TypeScript implementation or API validator; the relational invariants exist only in Python.
- **No CI enforcement yet:** the contract tests do not run in CI until Step 3.8.
- **No version-bump check:** nothing yet checks automatically that a schema change comes with the correct version bump.
- **Derived identifiers are content-based:** identical content gives identical identifiers.
- **Stricter Python reader:** the Python reader rejects integral floats such as `1.0` for integer fields, which the JSON Schema accepts.
- **Danish only in practice:** the schema accepts any BCP 47-style language tag; the pipeline currently produces Danish (`da`) only.
- **Real data limited:** the real export has been validated on one 59.5 s sample only.
