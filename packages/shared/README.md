# packages/shared

Language-independent contracts shared by the audio processor, the Cloudflare API and the web frontend.

> **Status:** the transcript JSON Schema plus the TypeScript package `@dls/shared` used by the API (and later the web app).

## TypeScript package (`src/`)

| Module | Contents |
| --- | --- |
| `transcript.ts` | `validateTranscript` (schema and relational invariants, same rules as the Python processor), `untranslatedSegments` |
| `identity.ts` | `lessonIdFor`, `transcriptIdFor` (UUIDv5), `isLessonId`, `sha256Hex`: identical to the processor's lesson identity |
| `api.ts` | API request and response types, header names, accepted audio content types |

Tests (`npm test -w packages/shared`) check the validator differentially against Ajv with the canonical schema, and the identity functions against vectors from the Python implementation. Workers forbid Ajv's runtime code generation, which is why the validator is hand-written.

## Schemas

| File | Contract | Version |
| --- | --- | --- |
| [schemas/transcript.v1.schema.json](schemas/transcript.v1.schema.json) | Public transcript (JSON Schema Draft 2020-12) | 1.0.x |
| [schemas/examples/](schemas/examples/) | Synthetic example documents valid against the schema | 1.0.0 |

The schema is the single source of truth for the transcript format. JSON Schema cannot express every rule, so consumers must also enforce the relational invariants listed in the schema's `$comment` and in [Transcript data contract, section 6](../../docs/architecture/transcript-data-contract.md#6-validation-rules).

Rules for changing these files:

- Follow the [versioning policy](../../docs/architecture/transcript-data-contract.md#9-versioning-and-compatibility) and update the Python models and contract tests in `tools/audio-processor` in the same pull request.
- Examples must contain synthetic content only. Never add real recordings or transcripts.
- Examples are formatted exactly as the canonical serializer writes them (sorted keys, 2-space indentation, trailing newline); a test checks this.
