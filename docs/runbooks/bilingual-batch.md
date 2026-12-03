# Bilingual Batch Processing Runbook

This runbook covers `audio-processor translate` and `audio-processor batch`, which turn Danish audio into bilingual (Danish and English) lesson transcripts on the local Mac. The design is in [ADR 0007](../architecture/adr/0007-local-translation-and-guarded-batch.md). Installation and the `transcribe` command are in the [CLI runbook](audio-processor-cli.md).

All processing is local and offline. Audio, transcripts and translations never leave the machine.

## 1. Installation

```bash
cd tools/audio-processor
uv sync --locked --extra mlx --extra translate
```

Both extras are for Apple Silicon only.

## 2. Explicit model downloads (once)

Models are never downloaded during processing. Download them once, while online:

```bash
# Whisper Medium (transcription), see the CLI runbook
# OPUS-MT Danish/Nordic→English (translation), about 468 MB, CC-BY-4.0
uv run --extra translate hf download Helsinki-NLP/opus-mt-tc-big-gmq-en \
  --revision b243b46fc9e1eaf068ae0d8ae896ac1acd7d2380 \
  config.json generation_config.json model.safetensors source.spm \
  special_tokens_map.json target.spm tokenizer_config.json vocab.json
```

Every file is checked against its pinned size and SHA-256 before loading. If the model is missing, the error message prints this command.

**Attribution:** wherever translations are shown, credit "Translations by OPUS-MT (Helsinki-NLP), CC-BY-4.0".

## 3. Batch processing

```bash
mkdir -p ../../data/transcripts
uv run --extra mlx --extra translate audio-processor batch ../../data/audio -o ../../data/transcripts
```

- `INPUT...` takes files and directories; add `-r` to search directories recursively. Supported formats: AAC, FLAC, M4A, MP3 and WAV.
- `--no-translate` produces Danish transcripts only.
- `--model small`, `--mlx-cache-limit-mib`, `--device cpu|mps` and `--translation-model-path` work as in the single-file commands.
- `--json` prints the batch report. Progress and errors go to stderr.

The output directory must exist, and it must be outside the repository or ignored by Git. Otherwise the batch refuses to start.

### Output layout

```text
data/transcripts/
├── lessons/<lesson_id>/<profile fingerprint>/
│   ├── transcript.da.json   # Danish transcript (stage 1)
│   ├── transcript.json      # bilingual transcript (contract v1, translations.en)
│   └── manifest.json        # written last: audio hash, models, timing, quality, resources
├── reports/batch-<UTC time>-<batch id>.json
└── .staging/                # working files of a running batch, removed when it ends
```

`lesson_id` is the first 32 hex digits of the audio's SHA-256, so the same recording always maps to the same lesson. The profile fingerprint (16 hex digits) identifies the models and output-affecting settings. A run with another model, or with `--no-translate`, writes a separate variant and never reuses another profile's outputs. The report and each manifest record the full profile.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Every file completed or was skipped |
| 1 | A file failed, the batch stopped for resource protection, or a usage or setup error occurred |
| 130 | Interrupted (Ctrl-C). Nothing partial was published |

## 4. Resuming and re-running

Run the same command again. Lessons with a manifest are skipped, and a stage output that exists and validates is reused. Duplicate recordings in one batch are processed once.

Outputs are never overwritten. Before a completed lesson is skipped, its transcript is checked against the SHA-256 in its manifest. A modified or incomplete lesson fails with a message to inspect it; it is not silently redone. A lesson is completed only when every speech segment has an English translation.

A worker that crashes is retried once. A reported failure (for example a missing model) is not retried; fix the cause and run again.

## 5. Resource protection

| Check | When | Default |
| --- | --- | --- |
| Free disk | Before each stage | At least 2 GiB |
| Memory pressure | Before each stage | Starts at normal pressure. At warning, waits up to 60 s, then starts. Never starts at critical |
| Memory pressure | During each stage (every 1 s) | Stops the stage at critical |
| Swap growth | During each stage | Stops the stage at more than 2 GiB in the stage, or more than 3 GiB in the batch |
| Timeout | During each stage | Transcription: 600 s + 1 × audio length. Translation: 600 s + 0.5 × audio length |

A stopped stage receives SIGTERM, and SIGKILL 30 s later. A resource stop ends the batch, and the remaining files are reported as `not_started`. Close memory-heavy applications and run the batch again: it resumes.

## 6. Quality warnings

The manifest and report flag the following. Review them before relying on a lesson:

- **Long gaps:** 10 s or more without a segment. These can be music or silence, or possibly omitted speech.
- **Sparse segments:** 8 s or longer with fewer than 0.5 words per second. This can indicate omitted speech.
- **Zero-duration words:** these cannot be highlighted individually during playback.
- **Copied translations:** an English text equal to the Danish text may be untranslated.

Warnings point to places worth checking. They do not prove an error, and they do not correct anything.

## 7. Single-file translation

```bash
uv run --extra translate audio-processor translate lesson.da.json -o lesson.json
```

The command adds `translations.en` to every speech segment. It refuses a transcript that already has English translations, and it never overwrites the output.

## 8. Measured behaviour (Milestone 1 smoke test, 2026-12-03)

The real pinned models (Whisper Medium and OPUS-MT) ran on a 59.5 s Danish sample on an Apple M3 with 16 GiB. The sample was passed twice, under two names:

| Check | Result |
| --- | --- |
| Model integrity | Both models verified before loading. OPUS-MT ran on MPS, offline |
| Stage times | Transcription 12.1 s, translation 7.1 s; the whole batch took 34.8 s |
| Resources | Peak memory pressure 2 (warning), with no stop. Swap growth 357 MB during transcription and 0 during translation |
| Duplicate | The second name was skipped as the same audio |
| Contract | All 12 speech segments translated. Danish text, timestamps, words and metadata were byte-identical to the Danish transcript |
| Re-run | Both files skipped; every output byte-identical |
| Quality | 8 of 12 segments accurate and fluent. Errors came from Whisper misspellings carried into the English, and from literal translation of proper nouns and specialist terms (for example Øresund as "ear sound") |

## 9. Troubleshooting

| Symptom | Cause and remedy |
| --- | --- |
| "is not in the local Hugging Face cache" or "is missing" | Download the model (section 2) |
| "has … bytes, expected" or "has SHA-256 …, expected" | The local file differs from the pinned file. Delete that snapshot and download it again |
| "inside the repository but not ignored by Git" | Use `data/transcripts/` or a directory outside the repository |
| "has no English translation" | A `--no-translate` run was interrupted before its manifest was written. Remove that `transcript.json`, or use another output directory |
| "Another batch is already running" | Wait for it to finish. The lock is released automatically when that process exits |
| Batch stopped: `memory_pressure` or `swap_growth` | Free memory and re-run. The report's `stop_detail` gives the measured values |
| A file failed | The report's stage record gives the error type and message |
| A stage failed with `NetworkAccessAttempt` | Code tried to reach the network while offline. Its output was discarded. Report it as a bug |
