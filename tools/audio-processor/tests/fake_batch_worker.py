"""Scripted stand-in for ``audio_processor.batch_worker`` (run as a child process by tests).

Behaviour per stage comes from the JSON file named by ``FAKE_WORKER_SCRIPT``::

    {"transcribe": "ok", "translate": "fail"}

Actions: ``ok`` (write a valid output and a completed result), ``fail`` (a reported
failure), ``crash`` (exit without a result), ``crash_once`` (crash on the first attempt per
input, then ``ok``), ``sleep`` (hang until stopped), ``wrong_id`` (``ok`` with another
transcript identifier), ``zero_word`` (``ok`` with a zero-duration word), ``copy``
(translations equal to the Danish text), ``no_output``
(report success without writing the output).
A per-input override can be given as ``{"translate:<input file stem>": "fail"}``.
"""

import json
import os
import sys
import time
from pathlib import Path

from audio_processor.batch_worker import ModelRecord, StageJob, StageResult
from audio_processor.public_transcript import dumps, loads, validate_data

EXAMPLE = Path(__file__).resolve().parents[3] / (
    "packages/shared/schemas/examples/transcript.v1.minimal.json"
)


def _action(job: StageJob) -> str:
    script = json.loads(Path(os.environ["FAKE_WORKER_SCRIPT"]).read_text())
    key = f"{job.stage}:{job.input_path.stem}"
    return str(script.get(key, script.get(job.stage, "ok")))


def _danish(transcript_id: str, *, zero_word: bool = False) -> bytes:
    data = json.loads(EXAMPLE.read_text())
    data["transcript_id"] = transcript_id
    if zero_word:
        word = data["segments"][0]["words"][1]
        word["end_ms"] = word["start_ms"]
    return dumps(validate_data(data)).encode()


def _english(source: Path, *, copy: bool = False) -> bytes:
    data = loads(source.read_bytes()).model_dump(mode="json")
    for segment in data["segments"]:
        if any(character.isalnum() for character in segment["text"]):
            text = segment["text"] if copy else f"EN({segment['text']})"
            segment["translations"]["en"] = {"text": text}
    return dumps(validate_data(data)).encode()


def main() -> int:
    job = StageJob.model_validate_json(Path(sys.argv[1]).read_text())
    action = _action(job)
    counter = job.result_path.parents[1] / f"attempts-{job.stage}-{job.input_path.stem}"
    attempts = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(attempts))
    if action == "crash" or (action == "crash_once" and attempts == 1):
        return 3
    if action == "sleep":
        time.sleep(60)
    if action == "fail":
        result = StageResult(
            stage=job.stage,
            status="failed",
            error_type="InferenceError",
            message="scripted failure",
            processing_seconds=0.0,
        )
    else:
        if action != "no_output":
            if job.stage == "transcribe":
                transcript_id = job.transcript_id or ""
                if action == "wrong_id":
                    transcript_id = "00000000-0000-4000-8000-000000000000"
                job.output_path.write_bytes(_danish(transcript_id, zero_word=action == "zero_word"))
            else:
                job.output_path.write_bytes(_english(job.input_path, copy=action == "copy"))
        result = StageResult(
            stage=job.stage,
            status="completed",
            processing_seconds=0.01,
            model=ModelRecord(backend=f"fake-{job.stage}", model="fake/model", revision="1"),
        )
    job.result_path.write_text(result.model_dump_json())
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
