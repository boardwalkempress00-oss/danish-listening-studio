# ADR 0006: Whisper Model Selection and Bounded MLX Cache

- **Status:** Accepted
- **Date:** 2026-12-03

## Context

[ADR 0002](0002-local-ai-processing.md) places transcription on the user's own machine. Until Step 3.9.6E.2, production transcription used Whisper Small, and two review findings were open:

- **M3:** pinned weights were checked at download but not before loading.
- **M4:** the MLX buffer cache was left at its default limit, which is about 15,565 MiB on the 16 GiB reference Mac and so effectively unbounded.

Steps 3.9.3–3.9.6 benchmarked four pinned MLX Whisper models (Small, Medium, Large-v3-Turbo, Large-v3) on one Apple M3 with 16 GiB. They used three recordings of 59.5 s, 6.6 min and 56.8 min, and 233 words of human-reviewed reference transcript. The evidence, its limits and the report IDs are in the [Whisper benchmark evaluation](../whisper-benchmark-evaluation.md). In summary:

- **Accuracy:** Medium had the lowest pooled word error rate (about 13%), against 23.6% for Small, 27.9% for Large-v3 and 50.2% for Turbo. Medium also had no large omissions.
  - Turbo was best on one reference but omitted most of the other.
  - Large-v3 inserted and omitted text, and its timestamps failed validation.
- **Speed:** Medium transcribes at about 7× real time on this Mac (warm RTF 0.134–0.143). Small is about 2.5–3× faster than that.
- **Memory:** without a cache limit, the retained MLX cache grew with audio length, up to 7,428 MiB. Three long-audio sessions were stopped by the swap or memory-pressure safeguards.
  - With a 1024 MiB limit, Small and Medium completed the 56.8-minute recording with no swap growth.
  - Small's runtime cost of the limit on the 6.6-minute recording was +0.7% (warm) to +5.2% (cold).
- **Reproducibility:** with the limit, Medium's output on the 56.8-minute recording was identical across all 6 runs in 3 processes. Small's was not.

The [transcript data contract](../transcript-data-contract.md) is version 1, and consumers already depend on it. Changing the model must not change the contract.

## Decision

1. **Medium is the production default.** `audio-processor transcribe` without model options uses `mlx-community/whisper-medium-mlx` at revision `7fc08c4eac4c316526498f147dfdee6f6303f975`.
2. **Small is the explicit fallback.** It is used only with `--model small`. There is **no automatic fallback**: if Medium is missing or fails verification, the run fails with an error that names the remedy.
3. **The 1024 MiB MLX cache limit is the default.**
   - The limit is set immediately before inference and the previous value is restored afterwards: after success, after an error and after an interruption.
   - Transcriptions in one process are serialized by a lock, so they cannot change each other's limit.
   - `--mlx-cache-limit-mib` (1–65536) chooses another value. `--no-mlx-cache-limit` leaves MLX's existing setting unchanged; it does not mean an unlimited cache.
4. **Registered models are pinned and verified.**
   - Every revision and SHA-256 checksum is defined once, in the shared registry `audio_processor/model_registry.py`, which the benchmark also uses.
   - A registered model given without a revision resolves to its pinned commit.
   - Before loading, `config.json` and the weights are hashed and checked. Any mismatch fails closed.
   - Custom repositories, revisions and local paths remain possible, and they are reported as `unverified`.
   - Large-v3 and Large-v3-Turbo stay in the registry for benchmarking only. `transcribe` rejects them.
5. **Inference is local and offline.** Models load only from the local cache, and they are never downloaded implicitly. Downloading is a separate, explicit step taken by the user.
6. **Audio is transcribed at its original 1.0× speed.** The benchmark accuracy applies only to that condition. Slowed playback is a player feature, never a transcription input.
7. **Public transcript v1 stays compatible.**
   - The transcript format does not change. The model identifier it already records is now Medium's.
   - The CLI's JSON summary keeps `summary_version` 1 and gains only optional fields: `alias`, `integrity`, `mlx_cache_limit_mib` and `mlx_cache_setting`.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Keep Small as the default | About twice Medium's pooled error rate (23.6% against about 13%). Its speed advantage matters less for offline batch work than accuracy does for learners |
| Large-v3-Turbo as the default | Best on Reference A, but it omitted most of Reference B (84-word deletion run, pooled WER 50.2%). A silent omission is worse for learners than a slower model |
| Large-v3 as the default | Slowest (RTF about 0.21–0.27), largest (3.08 GB weights, about 3.5 GiB MLX peak), and its timestamps failed validation after normalization. Its session on 6.6 minutes of audio was stopped by the swap safeguard |
| Automatic fallback from Medium to Small | Would silently change accuracy and the recorded model, and would hide a missing or tampered model. An explicit failure is safer and easier to diagnose |
| No cache limit (keep MLX's default) | Retained cache grew to 5–7 GiB on 6.6-minute audio, and long-audio sessions without a limit were stopped by the safeguards |
| Clear the MLX cache after each call instead of limiting it | It does not bound memory during a long single transcription, which is where the cache grew. It was not tested |
| A smaller or larger limit than 1024 MiB | Only 1024 MiB was measured. It removed swap growth at a small speed cost. Other values would be untested guesses |
| Unpinned repositories (`main`) or verification at download only | A changed or corrupted upload would be used silently. Verification at load time closes M3 for registered models |
| Translate or transcribe at reduced playback speed | Not benchmarked; changes timing. Speed control belongs to the player |

## Positive consequences

- Medium gave the lowest error rate and no large omissions on the reviewed references, so learners should get noticeably fewer transcript errors than with Small.
- A tampered, truncated or substituted registered model is refused before loading (M3 resolved for registered models in production).
- Retained MLX cache stays near 1 GiB however long the recording is (M4 resolved), and 57-minute audio completed with no swap growth in the benchmark.
- Medium's long-audio output was identical across processes, which simplifies reprocessing and comparison.
- One registry is the only place where pins are defined, for both production and the benchmark. A test fails if a pin is duplicated anywhere else.
- Existing transcripts, consumers and automation keep working: the contract is unchanged and the summary fields are additive.

## Negative consequences and trade-offs

- **Slower and larger:** Medium is about 2.5–3× slower than Small. A 57-minute recording takes about 8 minutes. Its weights are 1.52 GB rather than 0.48 GB, and its MLX peak is about 3.6 GiB on long audio rather than about 2.7 GiB.
- **Migration step:** users must download Medium, or pass `--model small`. A registered repository given without a revision now resolves to its pin instead of the cached `main`.
- **Verification cost:** every backend preparation re-hashes the weights, which takes about 0.6 s for Medium.
- **The cache limit is not a memory limit:** it does not cap peak memory, RSS or other processes. The production smoke test of Medium grew system swap by 1,386 MiB, with pressure level 2, and the cause is unverified.
- **Process-global setting:** MLX has one cache limit per process. Unrelated MLX code in the same process is not coordinated with it.
- **Thin evidence:**
  - one Mac;
  - three recordings;
  - 233 reviewed words, from a single-pass review;
  - Reference B scored with a preliminary alignment.
- **Open risks:** an unverified suspected omission of about 25 s by Medium on the 56.8-minute recording; 3.6% zero-duration words in Medium's long-audio output; outputs that differ between processes in some cases.
- **Verification-to-load race:** a file changed between hashing and loading would not be detected.

## Mitigation strategies

- **Production resource protection is a mandatory prerequisite for batch ingestion.** It covers:
  - a resource preflight;
  - memory-pressure and swap-growth monitoring per worker and per session;
  - safe interruption and clean-up;
  - atomic publication;
  - structured failure reports.

  It will reuse the benchmark's monitoring components. See the [evaluation, section 13](../whisper-benchmark-evaluation.md#13-prerequisite-production-resource-protection).
- **Small stays one flag away** for constrained machines or quick drafts, and the choice is recorded in the transcript's model identifier.
- **The CLI reports model integrity and the cache setting** in human and JSON output, and warns on stderr when a model is unverified.
- **The tracked technical debt** includes the suspected omission, zero-duration words, determinism, reference verification, chunking and the verification race. It is prioritized in the [evaluation, section 17](../whisper-benchmark-evaluation.md#17-prioritized-technical-debt).
- **New models and settings go through the benchmark first.** Adding a model or changing the limit requires a benchmark on the same datasets and an update to this ADR or a successor.

## Conditions for revisiting

- Fully verified references, or a larger reference set, change the accuracy ranking.
- Listening confirms the suspected Medium omission, or more omissions are found in long audio.
- Production resource monitoring shows that Medium regularly causes swap growth or pressure on the target machine.
- The target hardware changes (memory size, chip) or transcription moves to another machine.
- A new MLX Whisper release, MLX version or model conversion (for example a quantized Medium or a fixed Turbo) is available and benchmarks better.
- Chunked transcription is implemented, which changes memory behaviour and may change the right cache limit.
- MLX offers a per-call or total memory limit.
