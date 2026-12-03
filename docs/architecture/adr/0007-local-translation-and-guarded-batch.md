# ADR 0007: Local Translation Model and Guarded Batch Processing

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

Milestone 1 completes the local bilingual processor: Danish audio in, a validated bilingual transcript out, for many files at once. [ADR 0002](0002-local-ai-processing.md) requires translation to run locally and offline. The target machine is an Apple M3 with 16 GiB, which also runs Whisper Medium ([ADR 0006](0006-whisper-model-selection-bounded-mlx-cache.md)).

The [Whisper benchmark evaluation](../whisper-benchmark-evaluation.md#17-prioritized-technical-debt) made production memory and swap protection a P0 prerequisite for batch ingestion. It also asked for input-based idempotency, because Whisper output can differ between processes.

The [transcript contract](../transcript-data-contract.md) already reserves a per-segment `translations` map. Version 1 must not change.

## Decision

### Translation model

1. **Model:** [`Helsinki-NLP/opus-mt-tc-big-gmq-en`](https://huggingface.co/Helsinki-NLP/opus-mt-tc-big-gmq-en), revision `b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380`.
   - It is a transformer-big Marian model with about 240M parameters, run with Hugging Face Transformers on MPS, or on CPU as a fallback.
   - **Licence:** CC-BY-4.0. Attribution is required wherever translations are shown ([THIRD_PARTY_NOTICES.md](../../../THIRD_PARTY_NOTICES.md)).
   - **Size:** 8 files, 467,950,598 bytes, of which 465,012,530 bytes are float16 safetensors weights.
   - **Published quality (dan→eng):** BLEU 65.9 on Tatoeba and 49.3 on FLORES-101.
2. **Pinned and verified:** every file's size and SHA-256 is pinned in `marian_backend.py`. They are checked before loading, and any mismatch fails closed. The weights are loaded with `use_safetensors=True`, so pickle is never executed. The model is never downloaded implicitly.
3. **Unit of translation:** the transcript segment. Each English text inherits its segment's timestamps. Danish text, word timings and identifiers are never modified, and segments without speech are not translated. There is no word-level cross-language alignment.
4. **Decoding:** beam search (4 beams), no sampling, and a token limit capped at the model's position limit.
5. **Provenance:** the model, revision, integrity and device are recorded in the lesson manifest and the batch report, not in the public transcript. This keeps contract version 1 unchanged.

### Batch processing

1. **Resource guard (P0):**
   - Before each stage: at least 2 GiB of free disk; no more than 3 GiB of swap growth for the session; memory pressure normal. At warning pressure the guard waits up to 60 s for recovery, then starts. It never starts at critical pressure.
   - During each stage, sampled every second: the stage is stopped on critical pressure, on more than 2 GiB of swap growth in the stage, on more than 3 GiB in the session, or at the stage timeout.
   - The guard reuses the benchmark's macOS probes. A resource stop ends the batch, and the remaining files are reported as `not_started`.
2. **Process isolation:** each stage (transcribe, translate) runs in its own child process and process group. That process is offline (offline environment plus a network guard). Stopping it sends SIGTERM, then SIGKILL after 30 s. Model memory is released when the child exits.
3. **Idempotency:**
   - A lesson is keyed by the audio's SHA-256: `lesson_id` is its first 32 hex digits, and `transcript_id` is a UUIDv5 of it.
   - Outputs are also keyed by the **processing profile**: the pipeline version, the resolved Whisper model and revision, and the translation model, revision and decoding settings. Each profile writes to `lessons/<lesson_id>/<profile fingerprint>/`, so outputs of another model or configuration are never reused. The MLX cache limit and the translation device are excluded, because they do not change what is computed. Local model directories are identified by name only.
   - Within a profile, a stage output that exists and validates is reused, never regenerated.
   - The manifest is written last and marks completion. Before a completed lesson is skipped, its manifest must match the profile and the transcript's SHA-256 must match the manifest. Otherwise the file fails and nothing is overwritten.
   - A lesson is completed only if every speech segment has an English translation.
   - Files are published atomically, without overwriting. Concurrent batches on one output directory are prevented by a lock.
4. **Retries:** a crashed worker (no result) is retried once. A reported failure is not retried. A failure in one file does not stop the others.
5. **Quality warnings:** the manifest flags gaps of 10 s or more between segments, sparse segments (8 s or longer with fewer than 0.5 words per second) and zero-duration words. These warnings help locate possible omissions; they do not fix them.
6. **Private output:** batch output must be in a git-ignored location or outside the repository, which is checked before the batch starts. Reports contain file names and hashes, never paths or transcript text.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| `Helsinki-NLP/opus-mt-da-en` | Ships only a pickle `pytorch_model.bin`, which can execute code when loaded |
| NLLB-200 | Non-commercial licence (CC-BY-NC) |
| MADLAD-400 3B and 7B-class LLMs | Several GB; they would compete with Whisper for 16 GiB |
| Cloud translation | Excluded by ADR 0002 and the privacy rules |
| One process for the whole batch | Model memory accumulates and a runaway stage cannot be stopped safely |
| Output-based idempotency | Whisper output differs between processes, so outputs cannot identify a lesson |

## Positive consequences

- One command turns a folder of Danish audio into validated bilingual transcripts, and an interrupted batch can be resumed.
- Memory and swap are bounded per stage. A stage can be stopped without leaving partial outputs.
- The translation model is pinned, and decoding uses no sampling (beam search). Repeated decoding in one process was identical in tests; reproducibility across processes has not been measured.
- Contract version 1 is unchanged, so consumers need no update.

## Negative consequences and trade-offs

- Translation adds an optional `translate` extra (Transformers, SentencePiece, and PyTorch, which `mlx-whisper` already brings in). It is supported on Apple Silicon only, like `mlx`.
- Child processes add model-load time to every stage: a few seconds per file.
- Translation is segment-level only, with no word-level alignment between the languages.
- Outputs of each processing profile are stored separately, so a model change reprocesses every lesson and keeps the old outputs. Old variants are not cleaned up automatically.
- Single-file `transcribe` and `translate` are not resource-guarded.
- Translation quality on this project's audio has been checked on one 59.5 s sample: 8 of 12 segments were accurate. Errors came from Whisper misspellings and from literal translation of proper nouns and specialist terms.

## Mitigation strategies

- **Configuration changes:** outputs are keyed by a processing-profile fingerprint (see Decision, Batch processing, 3), so stale outputs are never reused.
- **Possible omissions and zero-duration words:** the quality warnings point to the places to review. They do not fix them.
- **Unguarded single-file commands:** use `batch` for real workloads.
- **Integrity:** pinned hashes are checked before every load. The verification-to-load race is not resolved, and it also applies to this model.
- **Cross-process non-determinism:** not resolved. Idempotent reuse means re-runs do not regenerate outputs.

## Conditions for revisiting

- Translation quality on real lessons is poor, or a better model with a permissive licence and safetensors weights becomes available.
- Long-audio batches hit the resource limits regularly, or the thresholds prove too strict or too loose.
- Sentence segmentation or word alignment between the languages is needed by the player.
- Processing moves to another machine class (no Apple Silicon, or less memory).
