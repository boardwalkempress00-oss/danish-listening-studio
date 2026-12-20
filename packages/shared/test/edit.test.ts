import { describe, expect, it } from "vitest";
import {
  alignWords,
  editProblems,
  meaningOf,
  planRetranslation,
  segmentChanged,
  type Transcript,
  type TranscriptSegment,
  type TranscriptWord,
  textMatchesWords,
  tokenize,
  validateTranscript,
  withDanishText,
  withEnglishText,
  withTranslations,
} from "../src/index.ts";

const w = (text: string, start_ms: number, end_ms: number, probability: number | null = 0.9) => ({
  text,
  start_ms,
  end_ms,
  probability,
});

/** "Jeg spiser rugbrød i dag." with a pause between "rugbrød" and "i". */
function sentence(): TranscriptSegment {
  const words = [
    w("Jeg", 1000, 1200),
    w("spiser", 1250, 1600),
    w("rugbrød", 1650, 2100),
    w("i", 2600, 2700),
    w("dag.", 2750, 3000),
  ];
  return {
    id: 0,
    start_ms: 1000,
    end_ms: 3000,
    text: "Jeg spiser rugbrød i dag.",
    words,
    translations: { en: { text: "I eat rye bread today." } },
  };
}

function doc(segments: TranscriptSegment[] = [sentence()]): Transcript {
  return {
    schema_version: "1.0.0",
    transcript_id: "6f1f5a3e-8a8e-5d0b-9c9e-2f8c1a4b7d10",
    language: "da",
    duration_ms: 5000,
    transcription: { backend: "synthetic", model: "synthetic", model_revision: null },
    segments,
  };
}

/** Timing invariants that highlighting relies on, checked by the canonical validator. */
function expectValid(segment: TranscriptSegment): void {
  const result = validateTranscript(doc([segment]));
  expect(result.ok ? [] : result.errors).toEqual([]);
  expect(textMatchesWords(segment)).toBe(true);
}

const times = (words: TranscriptWord[]) =>
  words.map((x) => [x.text, x.start_ms, x.end_ms, x.probability]);

describe("alignWords and withDanishText", () => {
  it("keeps every timestamp and confidence when nothing changes", () => {
    const s = sentence();
    expect(alignWords(s.words, s.text, s)).toEqual(s.words);
    expect(withDanishText(s, "  Jeg  spiser rugbrød i dag. ").words).toEqual(s.words);
  });

  it("corrects the spelling of one word in place", () => {
    const edited = withDanishText(sentence(), "Jeg spiser rugbrøt i dag.");
    expect(times(edited.words)).toEqual([
      ["Jeg", 1000, 1200, 0.9],
      ["spiser", 1250, 1600, 0.9],
      ["rugbrøt", 1650, 2100, null],
      ["i", 2600, 2700, 0.9],
      ["dag.", 2750, 3000, 0.9],
    ]);
    expect(edited.text).toBe("Jeg spiser rugbrøt i dag.");
    expectValid(edited);
  });

  it("corrects a whole sentence word for word, keeping each word's timing", () => {
    const edited = withDanishText(sentence(), "Vi spiste franskbrød i går.");
    expect(edited.words.map((x) => [x.start_ms, x.end_ms])).toEqual(
      sentence().words.map((x) => [x.start_ms, x.end_ms]),
    );
    expect(edited.words.every((x) => x.probability === null || x.text === "i")).toBe(true);
    expectValid(edited);
  });

  it("splits a word across the time of the word it replaces", () => {
    const edited = withDanishText(sentence(), "Jeg spiser rug brød i dag.");
    expect(times(edited.words).slice(2, 4)).toEqual([
      ["rug", 1650, 1843, null],
      ["brød", 1843, 2100, null],
    ]);
    expectValid(edited);
  });

  it("merges words into the time of both", () => {
    const edited = withDanishText(sentence(), "Jeg spiser rugbrød idag.");
    expect(times(edited.words).slice(3)).toEqual([["idag.", 2600, 3000, null]]);
    expectValid(edited);
  });

  it("removes a word and leaves the others untouched", () => {
    const edited = withDanishText(sentence(), "Jeg spiser rugbrød dag.");
    expect(times(edited.words)).toEqual([
      ["Jeg", 1000, 1200, 0.9],
      ["spiser", 1250, 1600, 0.9],
      ["rugbrød", 1650, 2100, 0.9],
      ["dag.", 2750, 3000, 0.9],
    ]);
    expectValid(edited);
  });

  it("puts an added word into the pause it was typed into", () => {
    const edited = withDanishText(sentence(), "Jeg spiser rugbrød også i dag.");
    expect(times(edited.words)[3]).toEqual(["også", 2100, 2600, null]);
    expectValid(edited);
  });

  it("gives words added without a pause zero duration instead of overlapping", () => {
    const edited = withDanishText(sentence(), "Jeg gerne spiser rugbrød i dag.");
    expect(times(edited.words)[1]).toEqual(["gerne", 1200, 1250, null]);
    const tight = { ...sentence(), words: [w("a", 1000, 1500), w("c", 1480, 2000)], text: "a c" };
    const inserted = withDanishText(tight, "a b c");
    expect(times(inserted.words)[1]).toEqual(["b", 1480, 1480, null]);
    expectValid(inserted);
  });

  it("adds words at the start and end within the sentence", () => {
    const edited = withDanishText(sentence(), "Ja, jeg spiser rugbrød i dag. Mmm");
    // "Ja, jeg" replaces "Jeg" (a different word): both share its time.
    expect(times(edited.words).slice(0, 2)).toEqual([
      ["Ja,", 1000, 1100, null],
      ["jeg", 1100, 1200, null],
    ]);
    const before = withDanishText(sentence(), "Ja, Jeg spiser rugbrød i dag.");
    expect(times(before.words)[0]).toEqual(["Ja,", 1000, 1000, null]);
    expect(edited.words.at(-1)?.end_ms).toBeLessThanOrEqual(3000);
    expectValid(edited);
  });

  it("times words typed into a sentence without words across the sentence", () => {
    const music = { ...sentence(), words: [], text: "♪" };
    const edited = withDanishText(music, "Hej med dig");
    expect(edited.words[0]?.start_ms).toBe(1000);
    expect(edited.words.at(-1)?.end_ms).toBe(3000);
    expectValid(edited);
    expect(withDanishText(sentence(), "♪").words).toEqual([]);
  });

  it("keeps the timing when retyping from an earlier draft (deterministic)", () => {
    const s = sentence();
    const twice = withDanishText(
      withDanishText(s, "Jeg spiser rug brød i dag."),
      "Jeg spiser rugbrød i dag.",
    );
    expect(times(twice.words)[2]).toEqual(["rugbrød", 1650, 2100, null]);
  });

  it("always produces valid timing for arbitrary edits", () => {
    const vocabulary = ["Jeg", "spiser", "rugbrød", "i", "dag.", "og", "ost", "nu", "Hej!"];
    let seed = 7;
    const random = () => {
      seed = (seed * 1103515245 + 12345) % 2 ** 31;
      return seed / 2 ** 31;
    };
    for (let run = 0; run < 300; run += 1) {
      const count = 1 + Math.floor(random() * 9);
      const text = Array.from(
        { length: count },
        () => vocabulary[Math.floor(random() * vocabulary.length)],
      ).join(" ");
      expectValid(withDanishText(sentence(), text));
    }
  });
});

describe("alignWords with overlapping and zero-length machine timing", () => {
  it("re-spaces words by character position without entering pauses", () => {
    const edited = withDanishText(sentence(), "Jeg spi ser rugbrødi dag.");
    expect(times(edited.words).slice(1, 4)).toEqual([
      ["spi", 1250, 1425, null],
      ["ser", 1425, 1600, null],
      ["rugbrødi", 1650, 2700, null],
    ]);
  });

  it("stays valid for random edits of overlapping words", () => {
    // Words overlapping by up to 50 ms and zero-duration words, as Whisper produces.
    const base: TranscriptSegment = {
      ...sentence(),
      text: "a bb ccc d ee",
      words: [
        w("a", 1000, 1300),
        w("bb", 1260, 1500),
        w("ccc", 1500, 1500),
        w("d", 1500, 2000),
        w("ee", 1960, 3000),
      ],
    };
    const vocabulary = ["a", "bb", "ccc", "d", "ee", "abb", "cccd", "x", "yy"];
    let seed = 11;
    const random = () => {
      seed = (seed * 1103515245 + 12345) % 2 ** 31;
      return seed / 2 ** 31;
    };
    expectValid(base);
    for (let run = 0; run < 500; run += 1) {
      const count = 1 + Math.floor(random() * 7);
      const text = Array.from(
        { length: count },
        () => vocabulary[Math.floor(random() * vocabulary.length)],
      ).join(" ");
      expectValid(withDanishText(base, text));
    }
  });
});

describe("editProblems", () => {
  it("accepts spelling and translation corrections", () => {
    const original = doc();
    const edited = doc([
      withEnglishText(withDanishText(sentence(), "Jeg spiser rugbrøt i dag."), "I eat rye bread."),
    ]);
    expect(editProblems(original, edited)).toEqual([]);
    expect(segmentChanged(sentence(), edited.segments[0] as TranscriptSegment)).toBe(true);
    expect(segmentChanged(sentence(), sentence())).toBe(false);
  });

  it("refuses changed sentence times, sentence count and document identity", () => {
    const original = doc();
    expect(editProblems(original, doc([{ ...sentence(), end_ms: 3100 }]))).toContain(
      "sentence 1: start and end times must not change",
    );
    expect(editProblems(original, doc([]))).toContain("the number of sentences must not change");
    expect(editProblems(original, { ...doc(), duration_ms: 6000 })).toContain(
      "duration_ms must not change",
    );
    expect(
      editProblems(original, { ...doc(), transcript_id: "00000000-0000-4000-8000-000000000000" }),
    ).toContain("transcript_id must not change");
  });

  it("refuses edited text that disagrees with its words, words with spaces and empty English", () => {
    const original = doc();
    expect(editProblems(original, doc([{ ...sentence(), text: "Noget andet." }]))).toContain(
      "sentence 1: the text must equal its words",
    );
    const spaced = {
      ...sentence(),
      text: "Jeg spiser rug brød i dag.",
      words: [
        w("Jeg", 1000, 1200),
        w("spiser", 1250, 1600),
        w("rug brød", 1650, 2100),
        w("i", 2600, 2700),
        w("dag.", 2750, 3000),
      ],
    };
    expect(editProblems(original, doc([spaced]))).toContain("sentence 1: a word contains a space");
    expect(editProblems(original, doc([withEnglishText(sentence(), " ")]))).toContain(
      "sentence 1: the English translation is empty",
    );
  });

  it("does not hold unchanged machine sentences to the text rule", () => {
    const loose = { ...sentence(), text: "Jeg spiser rugbrød i dag" };
    expect(editProblems(doc([loose]), doc([loose]))).toEqual([]);
  });

  it("tokenizes at any whitespace", () => {
    expect(tokenize(" a\tb\n c ")).toEqual(["a", "b", "c"]);
  });
});

describe("planRetranslation", () => {
  /** Sentence 0 as uploaded, sentence 1 a music marker without words or English. */
  const music = (): TranscriptSegment => ({
    id: 1,
    start_ms: 3500,
    end_ms: 4500,
    text: "♪",
    words: [],
    translations: {},
  });
  const original = () => doc([sentence(), music()]);

  it("asks for new English when only the Danish changed", () => {
    const edited = original();
    edited.segments[0] = withDanishText(edited.segments[0]!, "Jeg spiste rugbrød i dag.");
    const plan = planRetranslation(original(), original(), edited);
    expect(plan.sentences).toEqual([0]);
    expect(plan.document).toEqual(edited);
    // The stale English is not accepted on its own, but a pending translation is.
    expect(editProblems(original(), plan.document, new Set(plan.sentences))).toEqual([]);
  });

  it("keeps English the owner wrote and unchanged sentences", () => {
    const edited = original();
    edited.segments[0] = withEnglishText(
      withDanishText(edited.segments[0]!, "Jeg spiste rugbrød i dag."),
      "I ate rye bread today.",
    );
    const plan = planRetranslation(original(), original(), edited);
    expect(plan.sentences).toEqual([]);
    // Nothing to settle: the very same document (its bytes are stored as sent).
    expect(plan.document).toBe(edited);
  });

  it("keeps the English for corrections that do not change the meaning", () => {
    const plan = (text: string) => {
      const edited = original();
      edited.segments[0] = withDanishText(edited.segments[0]!, text);
      return planRetranslation(original(), original(), edited).sentences;
    };
    expect(plan("Jeg spiser rugbrød, i dag.")).toEqual([]);
    expect(plan("jeg spiser ”rugbrød” i dag")).toEqual([]);
    expect(plan("Jeg spiser rugbrødet i dag.")).toEqual([0]);
  });

  it("translates again when punctuation or capitals change the meaning", () => {
    const plan = (text: string) => {
      const edited = original();
      edited.segments[0] = withDanishText(edited.segments[0]!, text);
      return planRetranslation(original(), original(), edited).sentences;
    };
    expect(plan("Jeg spiser rugbrød i dag?")).toEqual([0]);
    expect(plan("Jeg spiser rugbrød i dag!")).toEqual([0]);
    expect(plan("Jeg spiser Rugbrød i dag.")).toEqual([0]);
  });

  it("knows which punctuation and capitals carry meaning", () => {
    const meaning = (text: string) => meaningOf({ ...sentence(), text });
    expect(meaning("Han bor i Venstre-byen, ikke?")).toBe("han bor i Venstrebyen ikke ?");
    expect(meaning("Det koster 2,5 kr. Det er 4-6 uger.")).toBe(
      "det koster 2,5 kr det er 4-6 uger",
    );
    expect(meaning("Det koster 25 kr.")).not.toBe(meaning("Det koster 2,5 kr."));
    expect(meaning("Partiet venstre")).not.toBe(meaning("Partiet Venstre"));
    expect(meaning("Han kom. Hun gik.")).toBe(meaning("han kom. hun gik"));
    expect(meaning("50 %")).toBe("50 %");
  });

  it("ignores spacing-only changes", () => {
    const edited = original();
    edited.segments[0] = { ...edited.segments[0]!, text: "  Jeg spiser rugbrød  i dag. " };
    expect(planRetranslation(original(), original(), edited).sentences).toEqual([]);
  });

  it("uses the uploaded English when the Danish is back to the original", () => {
    const base = original();
    base.segments[0] = withEnglishText(
      withDanishText(base.segments[0]!, "Jeg spiste rugbrød i dag."),
      "I ate rye bread today.",
    );
    const edited = structuredClone(base);
    edited.segments[0] = withDanishText(base.segments[0]!, "Jeg spiser rugbrød i dag.");
    const plan = planRetranslation(original(), base, edited);
    expect(plan.sentences).toEqual([]);
    expect(plan.document.segments[0]!.translations.en?.text).toBe("I eat rye bread today.");
  });

  it("translates speech typed into a sentence that had none, and drops English without speech", () => {
    const edited = original();
    edited.segments[1] = withDanishText(edited.segments[1]!, "Hm, ja.");
    edited.segments[0] = withDanishText(edited.segments[0]!, "♪");
    const plan = planRetranslation(original(), original(), edited);
    expect(plan.sentences).toEqual([1]);
    expect(plan.document.segments[0]!.translations).toEqual({});
    expect(editProblems(original(), plan.document)).toEqual([
      "sentence 2: the English translation is empty",
    ]);
    const done = withTranslations(plan.document, new Map([[1, " Hm, yes. "]]));
    expect(done.segments[1]!.translations.en?.text).toBe("Hm, yes.");
    expect(done.segments[0]).toBe(plan.document.segments[0]);
    expect(editProblems(original(), done)).toEqual([]);
    expect(validateTranscript(done).ok).toBe(true);
  });

  it("plans nothing for a different number of sentences (rejected by editProblems)", () => {
    const edited = doc([sentence()]);
    expect(planRetranslation(original(), original(), edited).sentences).toEqual([]);
  });
});
