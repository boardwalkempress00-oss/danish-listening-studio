"""Contract tests: the canonical JSON Schema and the Python models must not diverge.

The JSON Schema in packages/shared/schemas is the source of truth. These tests check that
it is a valid Draft 2020-12 schema, that every object has the same properties, required
properties and closed-object policy as the corresponding Pydantic model, that shared
patterns and limits are identical, and that a corpus of valid and invalid documents is
judged the same way by a standards-compliant validator and by the Python reader.
"""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import BaseModel

from audio_processor import public_transcript as contract
from audio_processor.errors import TranscriptContractError, UnsupportedSchemaVersionError
from audio_processor.public_transcript import (
    PublicSegment,
    PublicTranscript,
    PublicTranslation,
    PublicWord,
    TranscriptionInfo,
    dumps,
    loads,
)

pytestmark = pytest.mark.contract

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_DIR = REPO_ROOT / "packages" / "shared" / "schemas"
SCHEMA_PATH = SCHEMA_DIR / "transcript.v1.schema.json"
EXAMPLES = sorted((SCHEMA_DIR / "examples").glob("transcript.v1.*.json"))
SCHEMA: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
MINIMAL: dict[str, Any] = json.loads(
    (SCHEMA_DIR / "examples/transcript.v1.minimal.json").read_text()
)

OBJECTS: dict[str, tuple[dict[str, Any], type[BaseModel]]] = {
    "root": (SCHEMA, PublicTranscript),
    "transcription": (SCHEMA["$defs"]["transcription"], TranscriptionInfo),
    "segment": (SCHEMA["$defs"]["segment"], PublicSegment),
    "word": (SCHEMA["$defs"]["word"], PublicWord),
    "translation": (SCHEMA["$defs"]["translation"], PublicTranslation),
}


def schema_accepts(document: Any) -> bool:
    return VALIDATOR.is_valid(document)


def python_accepts(document: Any) -> bool:
    try:
        loads(json.dumps(document))
    except TranscriptContractError:
        return False
    return True


# --- Schema structure -----------------------------------------------------------------------


def test_schema_is_valid_draft_2020_12() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_examples_exist() -> None:
    assert len(EXAMPLES) >= 3


@pytest.mark.parametrize("name", sorted(OBJECTS))
def test_objects_have_identical_properties_and_required_sets(name: str) -> None:
    schema_object, model = OBJECTS[name]
    required_in_model = {field for field, info in model.model_fields.items() if info.is_required()}

    assert set(schema_object["properties"]) == set(model.model_fields)
    assert set(schema_object["required"]) == required_in_model


@pytest.mark.parametrize("name", sorted(OBJECTS))
def test_objects_are_closed_in_both(name: str) -> None:
    schema_object, model = OBJECTS[name]

    assert schema_object["additionalProperties"] is False
    assert model.model_config.get("extra") == "forbid"
    assert model.model_config.get("frozen") is True


def test_every_object_in_the_schema_is_closed() -> None:
    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and "propertyNames" not in node:
                assert node.get("additionalProperties") is False, node.get("description")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(SCHEMA)


def test_shared_patterns_are_identical() -> None:
    defs = SCHEMA["$defs"]
    properties = SCHEMA["properties"]
    transcription = defs["transcription"]["properties"]

    assert properties["schema_version"]["pattern"] == contract.SCHEMA_VERSION_PATTERN
    assert properties["transcript_id"]["pattern"] == contract.UUID_PATTERN
    assert defs["language_code"]["pattern"] == contract.LANGUAGE_PATTERN
    assert transcription["backend"]["pattern"] == contract.BACKEND_PATTERN
    assert transcription["model"]["pattern"] == contract.MODEL_PATTERN
    assert transcription["model_revision"]["oneOf"][0]["pattern"] == contract.REVISION_PATTERN


def test_limits_documented_in_schema_match_python() -> None:
    comment = SCHEMA["$comment"]

    assert f"at most {contract.MAX_OVERLAP_MS} ms" in comment
    assert f"duration_ms + {contract.MAX_END_OVERSHOOT_MS}" in comment
    assert SCHEMA["properties"]["duration_ms"]["minimum"] == 1
    assert SCHEMA["$defs"]["milliseconds"] == {"type": "integer", "minimum": 0}


def test_current_version_is_accepted_by_schema_pattern() -> None:
    assert schema_accepts({**MINIMAL, "schema_version": contract.SCHEMA_VERSION})


# --- Valid corpus ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_examples_are_valid_in_both_and_canonically_formatted(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    document = json.loads(text)

    assert schema_accepts(document), list(VALIDATOR.iter_errors(document))
    assert python_accepts(document)
    assert dumps(loads(text)) == text  # files are byte-identical to canonical output


# --- Invalid corpus -------------------------------------------------------------------------

Mutation = Callable[[dict[str, Any]], None]


def _set(path: tuple[Any, ...], value: Any) -> Mutation:
    def mutate(doc: dict[str, Any]) -> None:
        target: Any = doc
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return mutate


def _delete(path: tuple[Any, ...]) -> Mutation:
    def mutate(doc: dict[str, Any]) -> None:
        target: Any = doc
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return mutate


WORD0 = ("segments", 0, "words", 0)
SEG0 = ("segments", 0)

# Violations a JSON Schema validator detects: both implementations must reject them.
SCHEMA_DETECTABLE: dict[str, Mutation] = {
    "missing-schema-version": _delete(("schema_version",)),
    "newer-minor-version": _set(("schema_version",), "1.1.0"),
    "other-major-version": _set(("schema_version",), "2.0.0"),
    "short-version": _set(("schema_version",), "1.0"),
    "numeric-version": _set(("schema_version",), 1),
    "invalid-uuid": _set(("transcript_id",), "not-a-uuid"),
    "uppercase-uuid": _set(("transcript_id",), "3F2B8C1E-6D4A-5B9E-8C7D-1A2B3C4D5E6F"),
    "nil-uuid": _set(("transcript_id",), "00000000-0000-0000-0000-000000000000"),
    "invalid-language": _set(("language",), "Danish"),
    "zero-duration": _set(("duration_ms",), 0),
    "float-duration": _set(("duration_ms",), 4200.5),
    "string-duration": _set(("duration_ms",), "4200"),
    "unknown-root-property": _set(("comment",), "x"),
    "unknown-transcription-property": _set(("transcription", "device"), "gpu"),
    "unknown-segment-property": _set((*SEG0, "avg_logprob"), -0.3),
    "unknown-word-property": _set((*WORD0, "confidence"), 0.9),
    "unknown-translation-property": _set((*SEG0, "translations"), {"en": {"text": "Hi", "x": 1}}),
    "absolute-path-model": _set(("transcription", "model"), "/Users/someone/model"),
    "missing-model-revision": _delete(("transcription", "model_revision")),
    "negative-start": _set((*WORD0, "start_ms"), -1),
    "fractional-start": _set((*WORD0, "start_ms"), 1.5),
    "boolean-end": _set((*WORD0, "end_ms"), True),
    "probability-above-one": _set((*WORD0, "probability"), 1.5),
    "probability-below-zero": _set((*WORD0, "probability"), -0.1),
    "string-probability": _set((*WORD0, "probability"), "0.9"),
    "missing-probability": _delete((*WORD0, "probability")),
    "empty-word-text": _set((*WORD0, "text"), ""),
    "invalid-translation-key": _set((*SEG0, "translations"), {"EN": {"text": "Hi"}}),
    "empty-translation-text": _set((*SEG0, "translations"), {"en": {"text": ""}}),
    "translation-without-text": _set((*SEG0, "translations"), {"en": {}}),
    "missing-translations": _delete((*SEG0, "translations")),
    "segments-not-array": _set(("segments",), {}),
    "negative-segment-id": _set((*SEG0, "id"), -1),
}

# Relational violations JSON Schema cannot express: Python must reject them; the schema
# accepts them, which documents the gap every consumer must close itself.
RELATIONAL: dict[str, Mutation] = {
    "duplicate-segment-id": _set(("segments", 1, "id"), 0),
    "out-of-order-segment-ids": lambda d: d["segments"].reverse(),
    "word-end-before-start": _set((*WORD0, "start_ms"), 500),  # end_ms is 420
    "segment-end-before-start": _set(("segments", 2, "end_ms"), 2500),  # starts at 2600
    "word-outside-segment": _set((*SEG0, "start_ms"), 100),  # first word starts at 0
    "word-overlap-above-limit": _set(("segments", 0, "words", 1, "start_ms"), 300),
    "segment-overlap-above-limit": _set(("segments", 1, "start_ms"), 1800),
    "beyond-duration-limit": _set(("duration_ms",), 3500),
    "speech-segment-without-words": _set((*SEG0, "words"), []),
    "translation-into-source-language": _set((*SEG0, "translations"), {"da": {"text": "Hej"}}),
}


@pytest.mark.parametrize("mutation", list(SCHEMA_DETECTABLE.values()), ids=list(SCHEMA_DETECTABLE))
def test_schema_detectable_violations_are_rejected_by_both(mutation: Mutation) -> None:
    document = copy.deepcopy(MINIMAL)
    mutation(document)

    assert not schema_accepts(document)
    assert not python_accepts(document)


@pytest.mark.parametrize("mutation", list(RELATIONAL.values()), ids=list(RELATIONAL))
def test_relational_violations_are_rejected_by_python_only(mutation: Mutation) -> None:
    document = copy.deepcopy(MINIMAL)
    mutation(document)

    assert schema_accepts(document), "schema now expresses this rule: move it to SCHEMA_DETECTABLE"
    assert not python_accepts(document)


@pytest.mark.parametrize("version", ["1.1.0", "2.0.0", "0.9.0", "1.0", "v1.0.0", None, 1])
def test_unsupported_versions_raise_a_specific_error(version: Any) -> None:
    document = {**MINIMAL, "schema_version": version}
    if version is None:
        del document["schema_version"]

    with pytest.raises(UnsupportedSchemaVersionError):
        loads(json.dumps(document))


@pytest.mark.parametrize("version", ["1.0.0", "1.0.7", "1.0.12"])
def test_any_patch_of_supported_minor_is_accepted_by_both(version: str) -> None:
    document = {**MINIMAL, "schema_version": version}

    assert schema_accepts(document)
    assert loads(json.dumps(document)).schema_version == version
