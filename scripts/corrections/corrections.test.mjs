// Tests for the official-transcript check (ADR 0013). Synthetic sentences only: real transcripts
// and episode texts are private and never enter the repository.

import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  applyCorrections,
  checkDocument,
  serverTranslations,
  withEnglish,
  withOverrides,
} from "./apply.mjs";
import { englishFor, fixNames, reviewNotes } from "./english.mjs";
import { normalize, officialWords, planCorrections, similarity } from "./plan.mjs";
import { publish, saveRounds } from "./publish.mjs";
import { episodeNumber, episodeUrl, extractEpisodeText, fetchCached } from "./source.mjs";

/** A segment whose words are spaced 400 ms apart, starting at `start`. */
function segment(id, text, english, start) {
  const words = text.split(" ").map((word, k) => ({
    text: word,
    start_ms: start + k * 400,
    end_ms: start + k * 400 + 300,
    probability: 0.9,
  }));
  return {
    id,
    start_ms: start,
    end_ms: words.at(-1).end_ms,
    text,
    words,
    translations: { en: { text: english } },
  };
}

function transcript(sentences) {
  let start = 0;
  const segments = sentences.map(([da, en], id) => {
    const s = segment(id, da, en, start);
    start = s.end_ms + 500;
    return s;
  });
  return {
    schema_version: "1.0.0",
    transcript_id: "6f1f5a3e-8a8e-5d0b-9c9e-2f8c1a4b7d10",
    language: "da",
    duration_ms: start + 1000,
    transcription: { backend: "synthetic", model: "synthetic", model_revision: null },
    segments,
  };
}

const SPOKEN = transcript([
  ["Hej og velkommen til Dansk i ørene.", "Hello and welcome to Danish in the ears."],
  ["I dag taler vi om borger dk og Midi ID.", "Today we talk about borger dk and Midi ID."],
  ["Jeg synes, det er rigtig spændende.", "I think it is really exciting."],
  ["Mange mennesker bruger det hver dag.", "Many people use it every day."],
]);

const ARTICLE = [
  "Hej og velkommen til ”Dansk i ørerne”.",
  "I dag taler vi om borger.dk og MitID.",
  "Jeg synes, det er meget interessant.",
  "Mange mennesker bruger det hver dag.",
].join(" ");

describe("plan", () => {
  it("normalizes tokens and expands abbreviations to their spoken form", () => {
    assert.equal(normalize("Ørerne,"), "ørerne");
    assert.equal(normalize("50%"), "50procent");
    assert.deepEqual(officialWords("Fx bl.a. „hej“"), [
      "For",
      "eksempel",
      "blandt",
      "andet",
      "”hej”",
    ]);
    assert.equal(similarity("abc", "abc"), 1);
    assert.ok(similarity("ørene", "ørerne") > 0.75);
  });

  it("corrects recognition errors and keeps different wording as spoken", () => {
    const plan = planCorrections(SPOKEN, ARTICLE);
    const to = new Map(plan.sentences.map((s) => [s.index, s.to]));
    assert.equal(to.get(0), "Hej og velkommen til ”Dansk i ørerne”.");
    assert.equal(to.get(1), "I dag taler vi om borger.dk og MitID.");
    assert.equal(to.has(2), false, "a paraphrase is not replaced by the article");
    assert.equal(to.has(3), false, "an identical sentence is unchanged");
    assert.ok(plan.discrepancies.some((d) => d.sentence === 3));
  });

  it("proposes nothing when the article does not describe the recording", () => {
    const plan = planCorrections(SPOKEN, "Noget helt andet om vejret og havet i morgen.");
    assert.ok(plan.match < 0.6);
    assert.deepEqual(plan.sentences, []);
  });

  it("never moves a word into another sentence", () => {
    const plan = planCorrections(SPOKEN, ARTICLE);
    for (const { index, to } of plan.sentences) {
      assert.ok(to.split(" ").length >= SPOKEN.segments[index].words.length - 2);
    }
  });
});

describe("apply", () => {
  it("keeps sentence times and every untouched word timestamp", () => {
    const plan = planCorrections(SPOKEN, ARTICLE);
    const { document, applied, timing } = applyCorrections({
      original: SPOKEN,
      served: SPOKEN,
      sentences: plan.sentences,
    });
    assert.equal(applied.length, 2);
    document.segments.forEach((s, i) => {
      assert.equal(s.start_ms, SPOKEN.segments[i].start_ms);
      assert.equal(s.end_ms, SPOKEN.segments[i].end_ms);
    });
    assert.ok(timing.kept > 0);
    assert.deepEqual(checkDocument(SPOKEN, document), []);
  });

  it("keeps sentences the owner already corrected by hand", () => {
    const served = structuredClone(SPOKEN);
    served.segments[0].text = "Hej og velkommen til Dansk i Ørene.";
    served.segments[0].words[5].text = "Ørene.";
    const plan = planCorrections(SPOKEN, ARTICLE);
    const { document, keptManual } = applyCorrections({
      original: SPOKEN,
      served,
      sentences: plan.sentences,
    });
    assert.deepEqual(document.segments[0], served.segments[0]);
    assert.deepEqual(
      keptManual.map((k) => k.sentence),
      [1],
    );
  });

  it("applies an override on top of a sentence the owner corrected", () => {
    const served = structuredClone(SPOKEN);
    served.segments[2] = {
      ...withEnglish(served, new Map([[2, "Owner English."]])).segments[2],
    };
    served.segments[2].text = "Jeg synes, det er rigtigt spændende.";
    served.segments[2].words[4].text = "rigtigt";
    const sentences = withOverrides([], { 3: "Jeg synes, det er rigtig spændende!" }, SPOKEN);
    const { document, applied, keptManual } = applyCorrections({
      original: SPOKEN,
      served,
      sentences,
    });
    assert.deepEqual(keptManual, []);
    assert.equal(applied[0].keepEnglish, true);
    assert.equal(document.segments[2].text, "Jeg synes, det er rigtig spændende!");
    assert.equal(document.segments[2].translations.en.text, "Owner English.");
    assert.equal(document.segments[2].start_ms, served.segments[2].start_ms);
  });

  it("redoes sentences an interrupted run already saved", () => {
    const plan = planCorrections(SPOKEN, ARTICLE);
    const first = applyCorrections({ original: SPOKEN, served: SPOKEN, sentences: plan.sentences });
    const interrupted = withEnglish(first.document, new Map([[0, "Server English."]]));
    const again = applyCorrections({
      original: SPOKEN,
      served: interrupted,
      sentences: plan.sentences,
    });
    assert.deepEqual(again.keptManual, []);
    assert.deepEqual(again.document.segments[0].words, first.document.segments[0].words);
  });

  it("counts punctuation-only corrections as possible server translations", () => {
    const sentences = [{ index: 3, from: "", to: "Mange mennesker bruger det hver dag!" }];
    const { document } = applyCorrections({ original: SPOKEN, served: SPOKEN, sentences });
    assert.deepEqual(serverTranslations(SPOKEN, SPOKEN, document), [3]);
  });

  it("applies reviewed overrides and can keep a sentence as spoken", () => {
    const planned = [{ index: 1, from: "x", to: "y" }];
    const result = withOverrides(planned, { 1: "Hej.", 2: null }, SPOKEN);
    assert.deepEqual(
      result.map((s) => [s.index, s.to]),
      [[0, "Hej."]],
    );
    assert.throws(() => withOverrides([], { 9: "x" }, SPOKEN), /no such spoken sentence/u);
  });

  it("sets English and reports what the server would still translate", () => {
    const plan = planCorrections(SPOKEN, ARTICLE);
    const { document } = applyCorrections({
      original: SPOKEN,
      served: SPOKEN,
      sentences: plan.sentences,
    });
    assert.deepEqual(serverTranslations(SPOKEN, SPOKEN, document), [0, 1]);
    const english = withEnglish(
      document,
      new Map([[1, "Today we talk about borger.dk and MitID."]]),
    );
    assert.deepEqual(serverTranslations(SPOKEN, SPOKEN, english), [0]);
  });
});

describe("english", () => {
  it("fixes the podcast name and flags missing names and odd lengths", () => {
    assert.equal(fixNames("Welcome to Danish in the ears."), "Welcome to “Dansk i ørerne”.");
    assert.equal(fixNames("Welcome to “Dance in the Ears”."), "Welcome to “Dansk i ørerne”.");
    assert.deepEqual(reviewNotes("Vi bor i Aarhus nu.", "We live in Aarhus now."), []);
    assert.match(reviewNotes("Vi bor i Aarhus nu.", "We live there now.").join(), /Aarhus/u);
    assert.deepEqual(
      reviewNotes("Vi bor i Danmark. Grønland er stort.", "We live in Denmark. Greenland is big."),
      [],
    );
    assert.match(reviewNotes("Det er en lang sætning om mange ting.", "Yes.").join(), /ratio/u);
    const translated = { segments: [{ translations: { en: { text: "Danish in the ears" } } }] };
    assert.deepEqual([...englishFor(translated, [0])], [[0, "“Dansk i ørerne”"]]);
  });
});

describe("publish", () => {
  it("plans save rounds so the last save is exactly the final document", () => {
    const final = structuredClone(SPOKEN);
    final.segments.forEach((s) => {
      s.text = `${s.text} `.trim();
    });
    assert.deepEqual(saveRounds(SPOKEN, final, []), [final]);
    const rounds = saveRounds(SPOKEN, final, [0, 1, 2], 2);
    assert.equal(rounds.length, 3);
    assert.deepEqual(rounds[0].segments[2], SPOKEN.segments[2]);
    assert.deepEqual(rounds.at(-1), final);
  });

  it("chains If-Match through every save and stops on an error", () => {
    const calls = [];
    const client = {
      put: (_path, _body, headers) => {
        calls.push(headers["If-Match"]);
        const sha = String(calls.length).repeat(64);
        return {
          status: 200,
          body: JSON.stringify({ lesson: { transcript: { sha256: sha } }, translated: 0 }),
        };
      },
    };
    const result = publish(client, "lesson", "0".repeat(64), [SPOKEN, SPOKEN]);
    assert.deepEqual(calls, [`"${"0".repeat(64)}"`, `"${"1".repeat(64)}"`]);
    assert.equal(result.sha, "2".repeat(64));
    const failing = {
      put: () => ({ status: 412, body: JSON.stringify({ error: { code: "conflict" } }) }),
    };
    assert.throws(() => publish(failing, "lesson", "0".repeat(64), [SPOKEN]), /412/u);
  });
});

describe("source", () => {
  it("finds the episode page and its text", () => {
    assert.equal(episodeNumber("#116 Digitalisering"), 116);
    assert.equal(episodeNumber("Digitalisering"), null);
    const sitemap =
      "<url><loc>https://example.test/podcast/11-x/</loc></url><url><loc>https://example.test/podcast/116-digitalisering/</loc></url>";
    assert.equal(episodeUrl(sitemap, 116), "https://example.test/podcast/116-digitalisering/");
    assert.equal(episodeUrl(sitemap, 7), null);
    const words = Array.from({ length: 120 }, (_, k) => `ord${k}`).join(" ");
    const html = `<div class="secondline-themes-blog-single-excerpt"><p>${words} &amp; mere</p></div><div id="comments"><p>kommentar</p></div>`;
    const text = extractEpisodeText(html);
    assert.ok(text.endsWith("& mere"));
    assert.ok(!text.includes("kommentar"));
    assert.throws(() => extractEpisodeText("<p>nothing</p>"), /no episode text/u);
  });

  it("refuses to fetch outside the podcast site", async () => {
    await assert.rejects(
      fetchCached("https://example.test/x", "/nonexistent/dls-test-cache", { pause: 0 }),
      /refusing/u,
    );
  });
});
