// Plans corrections of a speech-recognition transcript against an official (published) text.
//
// Whisper is the reference for what was said and when; the official text is the linguistic
// reference for how it is written (ADR 0013). Words are aligned on a normalized form (lowercase,
// letters and digits only). Then, block by block:
//
// - Same word, different spelling of punctuation or case: the official form.
// - Recognition errors (similar words), joined or split words, numbers written differently:
//   the official form.
// - Short function words the recognizer dropped (or inserted): follow the official text.
// - Anything else (different wording, passages only in the audio or only in the article):
//   the spoken wording is kept and the difference is reported as a discrepancy, never guessed.
//
// Pure: no I/O. The result is applied with @dls/shared re-timing (apply.mjs).

/** Function words a recognizer typically drops or confuses; they never change the meaning. */
const FUNCTION_WORDS = new Set(
  `af at i en et de den det der dem som og så til på med for om er var har havde jeg vi man du
  han hun sig sin sit sine hans hendes deres mig os da når hvis men eller fra ud op over efter
  hvor hvad jo nok bare lige meget mere mest nogle nogen alle hver hvert sådan blev bliver kan
  vil skal ville kunne skulle også her der nu`.split(/\s+/u),
);
/** Words the article may leave out without changing what is said (others stay as spoken). */
const DROPPABLE = new Set(
  "et en at og så jo nu lige bare da den det de der af i til for på om".split(" "),
);
const FILLERS = new Set(["øh", "øhm", "hm", "hmm", "ehm", "eh", "mm"]);
/** Written abbreviations and the words a speaker says for them. */
const SPOKEN = new Map([
  ["fx", ["for", "eksempel"]],
  ["f.eks.", ["for", "eksempel"]],
  ["bl.a.", ["blandt", "andet"]],
  ["osv.", ["og", "så", "videre"]],
  ["ca.", ["cirka"]],
  ["dvs.", ["det", "vil", "sige"]],
  ["evt.", ["eventuelt"]],
  ["pga.", ["på", "grund", "af"]],
]);

/** Fixed spoken names written wrongly by the recognizer and absent from the article. */
const GLOSSARY = [
  [/\bBy Me a Coffee\b/gu, "Buy Me a Coffee"],
  // Recurring misspellings in this podcast's spoken introductions (kept as spoken otherwise).
  [/\bepisodeen\b/gu, "episoden"],
  [/\bepisodeerne\b/gu, "episoderne"],
  [/\bniveau (\d) udgaven\b/gu, "niveau $1-udgaven"],
  [/\balmindelig tempo\b/gu, "almindeligt tempo"],
  [/\bDanske Ørene\b/gu, "”Dansk i ørerne”"],
];

/** Comparison form of a word: lowercase letters and digits, "%" read as "procent". */
export function normalize(token) {
  return token
    .normalize("NFC")
    .toLowerCase()
    .replaceAll("%", "procent")
    .replace(/[^\p{L}\p{N}]+/gu, "");
}

/** Official text as words, with abbreviations written as spoken ("fx" → "for eksempel"). */
export function officialWords(text) {
  const words = [];
  // Danish quotation marks: ”…” (the articles mix “ and ”).
  const unified = text.replaceAll("“", "”").replaceAll("„", "”");
  for (const raw of unified.split(/\s+/u).filter((t) => t.length > 0)) {
    const match = /^(.*?)([,;:!?]*)$/u.exec(raw);
    const core = match?.[1] ?? raw;
    const tail = match?.[2] ?? "";
    const spoken = SPOKEN.get(core.toLowerCase());
    if (spoken === undefined) {
      words.push(raw);
      continue;
    }
    const expanded = [...spoken];
    if (core[0] !== undefined && core[0] !== core[0].toLowerCase()) {
      expanded[0] = expanded[0][0].toUpperCase() + expanded[0].slice(1);
    }
    expanded[expanded.length - 1] += tail;
    words.push(...expanded);
  }
  return words;
}

/** Levenshtein similarity in [0, 1]. */
export function similarity(a, b) {
  if (a === b) return 1;
  if (a.length === 0 || b.length === 0) return 0;
  let previous = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const current = [i];
    for (let j = 1; j <= b.length; j++) {
      current[j] = Math.min(
        previous[j] + 1,
        current[j - 1] + 1,
        previous[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1),
      );
    }
    previous = current;
  }
  return 1 - previous[b.length] / Math.max(a.length, b.length);
}

/** Longest-common-subsequence alignment as difflib-style opcodes. */
export function opcodes(a, b) {
  const n = a.length;
  const m = b.length;
  const width = m + 1;
  const table = new Int32Array((n + 1) * width);
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i * width + j] =
        a[i] === b[j]
          ? table[(i + 1) * width + j + 1] + 1
          : Math.max(table[(i + 1) * width + j], table[i * width + j + 1]);
    }
  }
  const ops = [];
  const push = (tag, i1, i2, j1, j2) => {
    const last = ops[ops.length - 1];
    if (last !== undefined && last.tag === tag && last.i2 === i1 && last.j2 === j1) {
      last.i2 = i2;
      last.j2 = j2;
    } else {
      ops.push({ tag, i1, i2, j1, j2 });
    }
  };
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) {
      push("equal", i, i + 1, j, j + 1);
      i++;
      j++;
    } else if (j < m && (i === n || table[i * width + j + 1] >= table[(i + 1) * width + j])) {
      push("insert", i, i, j, j + 1);
      j++;
    } else {
      push("delete", i, i + 1, j, j);
      i++;
    }
  }
  // Adjacent delete + insert runs form one replacement.
  const merged = [];
  for (const op of ops) {
    const last = merged[merged.length - 1];
    if (
      last !== undefined &&
      last.tag !== "equal" &&
      op.tag !== "equal" &&
      last.i2 === op.i1 &&
      last.j2 === op.j1
    ) {
      last.tag = "replace";
      last.i2 = op.i2;
      last.j2 = op.j2;
    } else {
      merged.push({ ...op });
    }
  }
  for (const op of merged) {
    if (op.tag === "replace" && op.i1 === op.i2) op.tag = "insert";
    if (op.tag === "replace" && op.j1 === op.j2) op.tag = "delete";
  }
  return merged;
}

const isFunctionWord = (word) => FUNCTION_WORDS.has(normalize(word));
/** "feks" (spoken "f.eks.") compares equal to "foreksempel". */
const SPOKEN_JOINED = new Map(
  [...SPOKEN].map(([written, spoken]) => [normalize(written), spoken.map(normalize).join("")]),
);
const canonical = (joined) => SPOKEN_JOINED.get(joined) ?? joined;
const endsSentence = (word) => /[.?!…]["”»’]*$/u.test(word ?? "");

/** Similar enough to be a misrecognition of the same word ("valpe" → "hvalpe"). */
function close(spoken, written) {
  const a = normalize(spoken);
  const b = normalize(written);
  const score = similarity(a, b);
  return score >= 0.75 || (score >= 0.5 && a[0] === b[0]);
}

/**
 * Decides one non-equal block. Returns, per ASR word, the words that replace it (null keeps the
 * spoken word), words to insert after the block, a discrepancy when the spoken wording is kept
 * although the official text differs, and whether the change is certain (`high`): a joined or
 * split word, or words that are all near-identical. Uncertain changes are not applied in
 * sentences whose wording differs from the article elsewhere (a paraphrase).
 */
function decide(asr, official) {
  const joinedA = asr.map(normalize).join("");
  const joinedB = official.map(normalize).join("");
  const accept = (high) => ({
    replace: spreadByCharacters(asr, official),
    discrepancy: null,
    accepted: true,
    high,
  });
  const keep = (kind) => ({
    replace: asr.map(() => null),
    discrepancy: { kind, spoken: asr.join(" "), official: official.join(" ") },
    accepted: false,
    high: false,
  });
  if (asr.length === 0) {
    // Only in the official text.
    return official.length <= 2 && official.every(isFunctionWord)
      ? { replace: [], insert: official, discrepancy: null, accepted: true, high: false }
      : { ...keep("in the article, not heard in the audio"), insert: [] };
  }
  if (official.length === 0) {
    // Only in the audio.
    const disposable = asr.every((word) => FILLERS.has(normalize(word)));
    if (disposable || (asr.length === 1 && DROPPABLE.has(normalize(asr[0])))) {
      return { replace: asr.map(() => []), discrepancy: null, accepted: true, high: disposable };
    }
    return keep("in the audio, not in the article");
  }
  if (canonical(joinedA) === canonical(joinedB)) return accept(true); // joined or split words
  const phrase = similarity(joinedA, joinedB);
  if (phrase >= 0.85 && Math.abs(asr.length - official.length) <= 2) return accept(true);
  if (asr.length === official.length) {
    if (phrase >= 0.6)
      return accept(
        asr.every((word, k) => similarity(normalize(word), normalize(official[k])) >= 0.75),
      );
    // Word by word: only similar words are recognition errors; "har"/"havde" is not.
    const replace = asr.map((word, k) => (close(word, official[k]) ? [official[k]] : null));
    const differing = replace.flatMap((words, k) => (words === null ? [k] : []));
    if (differing.length === 0) return { replace, discrepancy: null, accepted: true, high: false };
    if (differing.length * 2 >= asr.length) return keep("different wording");
    return {
      replace,
      discrepancy: {
        kind: "different wording",
        spoken: differing.map((k) => asr[k]).join(" "),
        official: differing.map((k) => official[k]).join(" "),
      },
      accepted: true,
      high: false,
    };
  }
  // A misheard phrase split differently ("Midi ID" → "MitID"); a rephrasing ("du lytter" →
  // "lytte") starts differently and stays as spoken.
  if (phrase >= 0.6 && Math.abs(asr.length - official.length) <= 2 && joinedA[0] === joinedB[0]) {
    return accept(false);
  }
  const small = asr.length <= 3 && official.length <= 3;
  if (small && [...asr, ...official].filter((w) => !isFunctionWord(w)).length <= 1) {
    return accept(false);
  }
  return keep(
    asr.length > official.length ? "in the audio, not in the article" : "different wording",
  );
}

/**
 * Distributes `words` over the spoken words by character position, so a joined word lands on
 * the spoken pieces it covers (and stays in their sentence).
 */
function spreadByCharacters(spoken, words) {
  const sizes = spoken.map((w) => Math.max(1, normalize(w).length));
  const total = sizes.reduce((n, x) => n + x, 0);
  const weights = words.map((w) => Math.max(1, normalize(w).length));
  const weightTotal = weights.reduce((n, x) => n + x, 0);
  const out = spoken.map(() => []);
  let done = 0;
  words.forEach((word, k) => {
    const middle = ((done + weights[k] / 2) / weightTotal) * total;
    done += weights[k];
    let index = 0;
    let start = 0;
    while (index < sizes.length - 1 && start + sizes[index] <= middle) {
      start += sizes[index];
      index++;
    }
    out[index].push(word);
  });
  return out;
}

/**
 * Plans corrections of `transcript` (public transcript contract) against `officialText`.
 *
 * Returns the proposed Danish text per changed sentence, the discrepancies kept as spoken, and
 * counts. `match` is the share of recognized words found in the official text; below
 * `minimumMatch` the article does not describe this recording and nothing is proposed.
 */
export function planCorrections(transcript, officialText, { minimumMatch = 0.6 } = {}) {
  const asr = [];
  transcript.segments.forEach((segment, s) => {
    for (const word of segment.words) asr.push({ s, text: word.text });
  });
  const official = officialWords(officialText);
  const a = asr.map((x) => normalize(x.text));
  const b = official.map(normalize);
  const ops = opcodes(a, b);
  const equalWords = ops.filter((op) => op.tag === "equal").reduce((n, op) => n + op.i2 - op.i1, 0);
  const match = asr.length === 0 ? 0 : equalWords / Math.max(asr.length, official.length);
  const result = {
    match,
    matchedWords: equalWords,
    spokenWords: asr.length,
    officialWords: official.length,
    sentences: [],
    discrepancies: [],
    /** Accepted changes of wording (spoken → written), for review. */
    changes: [],
    counts: { wording: 0, form: 0 },
  };
  if (match < minimumMatch) return result;

  const replacement = asr.map(() => null);
  const uncertain = asr.map(() => false);
  const insertAfter = new Map();
  const uncertainInserts = new Set();
  const paraphrased = new Set();
  for (const op of ops) {
    if (op.tag === "equal") {
      for (let k = 0; k < op.i2 - op.i1; k++) {
        const target = official[op.j1 + k];
        replacement[op.i1 + k] = [target];
        if (target !== asr[op.i1 + k].text) result.counts.form++;
      }
      continue;
    }
    const spoken = asr.slice(op.i1, op.i2).map((x) => x.text);
    const written = official.slice(op.j1, op.j2);
    const decision = decide(spoken, written);
    decision.replace.forEach((words, k) => {
      replacement[op.i1 + k] = words;
      uncertain[op.i1 + k] = words !== null && !decision.high;
    });
    if (decision.insert?.length) {
      insertAfter.set(op.i1 - 1, [...(insertAfter.get(op.i1 - 1) ?? []), ...decision.insert]);
      uncertainInserts.add(op.i1 - 1);
    }
    if (
      decision.discrepancy !== null &&
      decision.discrepancy.kind !== "in the article, not heard in the audio"
    ) {
      for (
        let k = Math.max(0, op.i1 - 1);
        k < Math.min(asr.length, Math.max(op.i2, op.i1 + 1));
        k++
      ) {
        paraphrased.add(asr[k].s);
      }
    }
    if (decision.accepted) {
      const sameWords = spoken.map(normalize).join("") === written.map(normalize).join("");
      if (sameWords) result.counts.form++;
      else {
        result.counts.wording++;
        const changed = decision.replace.flatMap((words, k) =>
          words !== null && words.join(" ") !== spoken[k] ? [k] : [],
        );
        const at = asr[Math.min(op.i1, asr.length - 1)];
        result.changes.push({
          sentence: (at?.s ?? 0) + 1,
          spoken: changed.length > 0 ? changed.map((k) => spoken[k]).join(" ") : spoken.join(" "),
          written: decision.insert?.length
            ? decision.insert.join(" ")
            : changed.map((k) => decision.replace[k].join(" ")).join(" "),
        });
      }
    }
    if (decision.discrepancy !== null) {
      const at = asr[Math.min(op.i1, asr.length - 1)];
      result.discrepancies.push({ sentence: (at?.s ?? 0) + 1, ...decision.discrepancy });
    }
  }

  // A sentence whose wording differs from the article (a paraphrase): keep its uncertain
  // changes as spoken, so spoken and written wording are never mixed into new text.
  asr.forEach((x, i) => {
    if (!paraphrased.has(x.s)) return;
    if (uncertain[i]) {
      result.discrepancies.push({
        sentence: x.s + 1,
        kind: "uncertain in a paraphrased sentence",
        spoken: x.text,
        official: replacement[i].join(" "),
      });
      replacement[i] = null;
    }
    if (uncertainInserts.has(i)) insertAfter.delete(i);
  });

  const formOnly = (i) =>
    replacement[i] !== null &&
    replacement[i].length === 1 &&
    normalize(replacement[i][0]) === normalize(asr[i].text);
  // The article's full stop before spoken lowercase text stays the spoken comma.
  asr.forEach((x, i) => {
    const next = asr[i + 1];
    if (next === undefined || next.s !== x.s || !formOnly(i)) return;
    const following = (replacement[i + 1] ?? [next.text])[0] ?? "";
    if (/\.$/u.test(replacement[i][0]) && /,$/u.test(x.text) && /^\p{Ll}/u.test(following)) {
      replacement[i] = null;
    }
  });

  // Next to wording kept as spoken, punctuation and capitalization stay as spoken too
  // ("hjemmeside, og dette er …" must not become "hjemmeside. og dette er …").
  const kept = (i) => i >= 0 && i < asr.length && replacement[i] === null;
  asr.forEach((x, i) => {
    const neighbourKept =
      (kept(i + 1) && asr[i + 1].s === x.s) || (kept(i - 1) && asr[i - 1].s === x.s);
    if (formOnly(i) && neighbourKept && replacement[i][0] !== x.text) replacement[i] = null;
  });

  // Words per sentence, with inserted words placed on the side of the sentence they belong to.
  const words = transcript.segments.map(() => []);
  const firstIndex = asr.length > 0 ? 0 : -1;
  const before = insertAfter.get(-1) ?? [];
  asr.forEach((x, i) => {
    if (i === firstIndex) words[x.s].push(...before);
    words[x.s].push(...(replacement[i] ?? [x.text]));
    const inserted = insertAfter.get(i);
    if (!inserted) return;
    const next = asr[i + 1];
    const current = words[x.s];
    if (next !== undefined && next.s !== x.s && endsSentence(current[current.length - 1])) {
      words[next.s].push(...inserted);
    } else {
      current.push(...inserted);
    }
  });
  transcript.segments.forEach((segment, s) => {
    if (segment.words.length === 0) return;
    const from = segment.words.map((w) => w.text).join(" ");
    const to = GLOSSARY.reduce(
      (text, [pattern, name]) => text.replace(pattern, name),
      words[s].join(" "),
    );
    if (to.trim() === "" || to === from) return;
    result.sentences.push({ index: s, from, to });
  });
  return result;
}
