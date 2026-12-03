import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { Ajv2020 } from "ajv/dist/2020.js";
import addFormats from "ajv-formats";
import { describe, expect, it } from "vitest";
import { type Transcript, untranslatedSegments, validateTranscript } from "../src/index.ts";

const schemas = fileURLToPath(new URL("../schemas/", import.meta.url));
const load = (path: string): unknown => JSON.parse(readFileSync(`${schemas}${path}`, "utf8"));
const schema = load("transcript.v1.schema.json") as object;
const ajv = new Ajv2020({ allErrors: true, strict: true });
addFormats.default(ajv);
const schemaValid = ajv.compile(schema);

const EXAMPLES = [
  "transcript.v1.minimal.json",
  "transcript.v1.silence.json",
  "transcript.v1.with-translations.json",
];

function example(name = "transcript.v1.with-translations.json"): Transcript {
  return structuredClone(load(`examples/${name}`)) as Transcript;
}

type Mutation = [string, (doc: Record<string, any>) => void];

// Structural mutations: the canonical schema and the TypeScript validator must agree.
const STRUCTURAL: Mutation[] = [
  [
    "unknown top-level property",
    (d) => {
      d.extra = 1;
    },
  ],
  [
    "missing segments",
    (d) => {
      delete d.segments;
    },
  ],
  [
    "schema version 2",
    (d) => {
      d.schema_version = "2.0.0";
    },
  ],
  [
    "schema version with leading zero",
    (d) => {
      d.schema_version = "1.0.01";
    },
  ],
  [
    "uppercase UUID",
    (d) => {
      d.transcript_id = d.transcript_id.toUpperCase();
    },
  ],
  [
    "bad language",
    (d) => {
      d.language = "Danish";
    },
  ],
  [
    "zero duration",
    (d) => {
      d.duration_ms = 0;
    },
  ],
  [
    "float duration",
    (d) => {
      d.duration_ms = 1.5;
    },
  ],
  [
    "string duration",
    (d) => {
      d.duration_ms = "100";
    },
  ],
  [
    "model with a path",
    (d) => {
      d.transcription.model = "/Users/x/model";
    },
  ],
  [
    "backend uppercase",
    (d) => {
      d.transcription.backend = "MLX";
    },
  ],
  [
    "null revision",
    (d) => {
      d.transcription.model_revision = null;
    },
  ],
  [
    "bad revision",
    (d) => {
      d.transcription.model_revision = "../x";
    },
  ],
  [
    "transcription extra",
    (d) => {
      d.transcription.extra = 1;
    },
  ],
  [
    "segments not array",
    (d) => {
      d.segments = {};
    },
  ],
  [
    "segment extra",
    (d) => {
      d.segments[0].extra = 1;
    },
  ],
  [
    "negative start",
    (d) => {
      d.segments[0].start_ms = -1;
    },
  ],
  [
    "segment text number",
    (d) => {
      d.segments[0].text = 1;
    },
  ],
  [
    "word empty text",
    (d) => {
      d.segments[0].words[0].text = "";
    },
  ],
  [
    "word probability > 1",
    (d) => {
      d.segments[0].words[0].probability = 1.5;
    },
  ],
  [
    "word probability null",
    (d) => {
      d.segments[0].words[0].probability = null;
    },
  ],
  [
    "word probability string",
    (d) => {
      d.segments[0].words[0].probability = "0.5";
    },
  ],
  [
    "word missing end",
    (d) => {
      delete d.segments[0].words[0].end_ms;
    },
  ],
  [
    "translation empty text",
    (d) => {
      d.segments[0].translations.en = { text: "" };
    },
  ],
  [
    "translation bad key",
    (d) => {
      d.segments[0].translations.EN = { text: "x" };
    },
  ],
  [
    "translation extra",
    (d) => {
      d.segments[0].translations.en = { text: "x", model: "y" };
    },
  ],
  [
    "translations array",
    (d) => {
      d.segments[0].translations = [];
    },
  ],
  ["document array", () => {}],
];

describe("transcript contract", () => {
  it.each(EXAMPLES)("accepts the shared example %s", (name) => {
    const doc = example(name);
    expect(schemaValid(doc)).toBe(true);
    expect(validateTranscript(doc)).toEqual({ ok: true, value: doc });
  });

  it.each(STRUCTURAL)("agrees with the JSON Schema: %s", (name, mutate) => {
    const doc: unknown = name === "document array" ? [] : example();
    mutate(doc as Record<string, any>);
    const result = validateTranscript(doc);
    expect(result.ok).toBe(schemaValid(doc));
  });

  const RELATIONAL: [string, (doc: Record<string, any>) => void, string][] = [
    [
      "segment id",
      (d) => {
        d.segments[1].id = 5;
      },
      "must equal its position",
    ],
    [
      "segment ends before start",
      (d) => {
        d.segments[2].end_ms = 2500;
      },
      "end_ms before start_ms",
    ],
    [
      "beyond duration",
      (d) => {
        d.duration_ms = 1;
      },
      "after duration_ms",
    ],
    [
      "segment order",
      (d) => {
        d.segments[2].start_ms = 1000;
      },
      "before the previous item",
    ],
    [
      "segment overlap",
      (d) => {
        d.segments[1].start_ms = 1800;
      },
      "overlaps the previous item",
    ],
    [
      "word overlap",
      (d) => {
        d.segments[0].words[1].start_ms = 300;
      },
      "overlaps the previous item",
    ],
    [
      "word ends before start",
      (d) => {
        d.segments[2].words[0].end_ms = 2650;
      },
      "end_ms before start_ms",
    ],
    [
      "speech without words",
      (d) => {
        d.segments[0].words = [];
      },
      "without word timestamps",
    ],
    [
      "translation into the source language",
      (d) => {
        d.segments[0].translations.da = { text: "x" };
      },
      "equals the source language",
    ],
    [
      "word outside segment",
      (d) => {
        d.segments[2].words[0].start_ms = 2500;
      },
      "outside its segment",
    ],
  ];

  it.each(RELATIONAL)("enforces relational invariant: %s", (_, mutate, message) => {
    const doc = example("transcript.v1.minimal.json") as unknown as Record<string, any>;
    mutate(doc);
    const result = validateTranscript(doc);
    expect(result.ok).toBe(false);
    expect(result.ok ? [] : result.errors.join("\n")).toContain(message);
  });

  it("lists speech segments without a translation", () => {
    const doc = example();
    expect(untranslatedSegments(doc, "en")).toEqual([]);
    const first = doc.segments.find((segment) => Object.keys(segment.translations).length > 0);
    if (first === undefined) throw new Error("example has no translations");
    first.translations = {};
    expect(untranslatedSegments(doc, "en")).toEqual([first.id]);
  });

  it("caps the number of reported errors", () => {
    const doc = example() as unknown as Record<string, any>;
    for (let index = 0; index < 40; index += 1) doc[`x${index}`] = index;
    const result = validateTranscript(doc);
    expect(result.ok ? 0 : result.errors.length).toBe(20);
  });
});
