# ADR 0002: Run transcription and translation locally

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Each lesson needs a Danish transcript with word-level timestamps and a sentence-aligned English translation. Cloud speech and translation APIs charge per minute or per character and require sending private, possibly copyrighted audio to a third party. Cloudflare Workers cannot run large models such as Whisper within their limits. The owner has a local workstation available for batch processing. Model performance on that hardware has not been measured.

## Decision

Run AI processing locally in `tools/audio-processor`:

- **Python** with full type hints.
- **FFmpeg** for probing, normalization and encoding.
- **Whisper** for Danish transcription with word-level timestamps.
- A **local Danish→English translation model**, selected in a separate approved task.
- **Batch processing** with idempotent, resumable runs keyed by audio content hash.
- Results are uploaded through the authenticated Workers API, never written to D1 or R2 directly.

Model choices and sizes will be selected based on measured quality and speed on the actual hardware.

## Alternatives considered

| Alternative | Reason not chosen |
| --- | --- |
| Cloud speech-to-text and translation APIs | Ongoing per-use cost; audio leaves the owner's control; vendor dependency |
| Cloudflare Workers AI | Possible billable usage beyond free allowances; audio processed by a third party; model choice and word-timestamp support constrained by the platform |
| Browser-side (WebAssembly/WebGPU) models | Too slow and memory-intensive on iPhone for long audio; battery cost |
| Manual transcription | Not scalable for batches |

## Positive consequences

- No per-minute AI cost.
- Audio is not sent to an AI provider.
- Full control over model versions, parameters and reprocessing.
- Local outputs in `data/transcripts/` act as a regenerable source of cloud data.

## Negative consequences and trade-offs

- Processing speed depends on local hardware; CPU-only machines may be slow for larger Whisper models.
- Lessons can only be added when the workstation is available.
- Model downloads use significant disk space.
- Local translation models may produce lower quality than leading cloud services.
- The operator is responsible for model environment setup and reproducibility.

## Mitigation strategies

- Make model and model size configurable; record model identifiers and pipeline version in each lesson manifest.
- Make batches resumable and idempotent so interruptions are cheap.
- Translate at sentence level to give the model context, and align English to Danish sentences rather than words.
- Pin Python dependencies and keep a lockfile for reproducible environments.
- Put Whisper, translation and FFmpeg behind adapter interfaces so models can be replaced.
- Test pipeline logic with small synthetic or licensed fixtures and mocked model outputs.

## Conditions for revisiting

- Measured local quality or speed is unacceptable for regular use.
- A cloud option becomes available within free allowances with acceptable privacy terms (requires approval).
- Processing needs to happen from a phone without the workstation.
- A substantially better local Danish model becomes available.
