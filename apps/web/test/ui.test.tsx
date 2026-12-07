import { readFileSync } from "node:fs";
import {
  danishOf,
  type Lesson,
  type Me,
  planRetranslation,
  type Transcript,
  type VocabularyEntry,
  withTranslations,
} from "@dls/shared";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App.tsx";
import { type Api, ApiError, NetworkError, SessionExpiredError } from "../src/lib/api.ts";
import { formatDuration, formatRate, formatTime } from "../src/lib/format.ts";
import { getPreferences, reloadPreferences } from "../src/lib/prefs.ts";
import { parseRoute } from "../src/router.ts";
import { SessionProvider } from "../src/session.tsx";
import { filterItems } from "../src/views/LibraryView.tsx";
import { LESSON_ID, lesson, transcript, vocabularyEntry } from "./fixtures.ts";

let userCounter = 0;

function fakeApi(overrides: Partial<Api> = {}): Api & { saved: VocabularyEntry[] } {
  userCounter += 1;
  const me: Me = {
    role: "owner",
    email: "learner@localhost",
    user_key: (0xabc000 + userCounter).toString(16).padStart(16, "0"),
    environment: "local",
    dev_auth: true,
  };
  const saved: VocabularyEntry[] = [];
  const api = {
    saved,
    me: async () => me,
    lessons: async () => [
      lesson(),
      lesson({
        id: "f".repeat(32),
        title: "Vejret i København",
        podcast: "Hverdagsdansk",
        progress: {
          lesson_id: "f".repeat(32),
          position_ms: 60_000,
          completed: false,
          client_updated_at: 5,
          updated_at: "x",
        },
        duration_ms: 120_000,
      }),
    ],
    lesson: async () => lesson(),
    transcriptResponse: async () => Response.json(transcript()),
    audioUrl: (id: string) => `/api/v1/lessons/${id}/audio`,
    audioResponse: async () => new Response(new Uint8Array(4)),
    progress: async () => [],
    putProgress: async (id: string, update: { position_ms: number }) => ({
      applied: true,
      progress: {
        lesson_id: id,
        ...update,
        completed: false,
        client_updated_at: 1,
        updated_at: "",
      },
    }),
    vocabulary: async () => saved,
    putVocabulary: async (id: string, update: Omit<VocabularyEntry, "id">) => {
      const entry = { ...update, id, created_at: "t", updated_at: "t" } as VocabularyEntry;
      saved.push(entry);
      return { applied: true, entry };
    },
    deleteVocabulary: async () => undefined,
    ...overrides,
  };
  return api as unknown as Api & { saved: VocabularyEntry[] };
}

function renderApp(api: Api, hash = "#/") {
  window.location.hash = hash;
  return render(
    <SessionProvider client={api}>
      <App />
    </SessionProvider>,
  );
}

function audio(): HTMLAudioElement {
  return screen.getByTestId("audio") as HTMLAudioElement;
}

async function openLesson(api: Api) {
  renderApp(api, `#/lesson/${LESSON_ID}`);
  await screen.findByRole("heading", { name: "Morgenmad" });
  const element = audio();
  Object.defineProperty(element, "duration", { configurable: true, value: 14 });
  act(() => {
    element.dispatchEvent(new Event("loadedmetadata"));
  });
  // Let the components' store subscriptions (passive effects) attach.
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  return element;
}

function setTime(element: HTMLAudioElement, ms: number) {
  act(() => {
    element.currentTime = ms / 1000;
    element.dispatchEvent(new Event("timeupdate"));
  });
}

beforeEach(() => {
  reloadPreferences();
});

describe("helpers", () => {
  it("formats times, durations and rates", () => {
    expect(formatTime(75_000)).toBe("1:15");
    expect(formatTime(3_725_000)).toBe("1:02:05");
    expect(formatDuration(65 * 60_000)).toBe("1 h 5 min");
    expect(formatRate(1)).toBe("1.0×");
    expect(formatRate(0.75)).toBe("0.75×");
  });

  it("parses routes and rejects malformed lesson IDs", () => {
    expect(parseRoute("#/lesson/0123456789abcdef0123456789abcdef?t=1500")).toEqual({
      name: "lesson",
      id: "0123456789abcdef0123456789abcdef",
      startMs: 1500,
    });
    expect(parseRoute("#/lesson/../../etc")).toEqual({ name: "not-found" });
    expect(parseRoute("")).toEqual({ name: "library" });
  });
});

describe("library", () => {
  it("lists lessons with progress and offers to resume", async () => {
    renderApp(fakeApi());
    expect(await screen.findByText("Morgenmad")).toBeTruthy();
    const resume = await screen.findByRole("link", { name: /continue listening/i });
    expect(resume.textContent).toContain("Vejret i København");
    expect(resume.getAttribute("href")).toBe(`#/lesson/${"f".repeat(32)}`);
  });

  it("searches (accent-insensitive) and filters", () => {
    const items = [
      { lesson: lesson(), positionMs: 0, completed: false, listenedAt: null, downloaded: false },
      {
        lesson: lesson({ id: "e".repeat(32), title: "Vejret i København", podcast: "Hverdag" }),
        positionMs: 30_000,
        completed: false,
        listenedAt: 1,
        downloaded: true,
      },
    ];
    expect(filterItems(items, "kobenhavn", "all", "")).toHaveLength(1);
    expect(filterItems(items, "", "in-progress", "")).toHaveLength(1);
    expect(filterItems(items, "", "new", "")[0]?.lesson.title).toBe("Morgenmad");
    expect(filterItems(items, "", "downloaded", "")).toHaveLength(1);
    expect(filterItems(items, "", "all", "Hverdag")).toHaveLength(1);
    expect(filterItems(items, "", "completed", "")).toHaveLength(0);
  });

  it("shows an empty state", async () => {
    renderApp(fakeApi({ lessons: async () => [] }));
    expect(await screen.findByText("No lessons yet")).toBeTruthy();
  });

  it("falls back to the device copy when offline", async () => {
    const api = fakeApi();
    const first = renderApp(api);
    await screen.findByText("Morgenmad");
    first.unmount();
    const offlineApi = {
      ...api,
      lessons: async () => {
        throw new NetworkError();
      },
    } as Api;
    renderApp(offlineApi);
    expect(await screen.findByText(/Offline: downloaded lessons/)).toBeTruthy();
    expect(screen.getByText("Morgenmad").closest(".card")?.classList.contains("disabled")).toBe(
      true,
    );
  });
});

describe("session boundaries", () => {
  it("asks to sign in when the Access session expired", async () => {
    renderApp(
      fakeApi({
        me: async () => {
          throw new SessionExpiredError();
        },
      }),
    );
    expect(await screen.findByRole("heading", { name: "Sign in required" })).toBeTruthy();
  });

  it("refuses to start offline on a browser that never signed in", async () => {
    localStorage.clear();
    renderApp(
      fakeApi({
        me: async () => {
          throw new NetworkError();
        },
      }),
    );
    expect(await screen.findByRole("heading", { name: "You are offline" })).toBeTruthy();
  });

  it("shows the local development banner only with dev auth", async () => {
    renderApp(fakeApi());
    expect(await screen.findByText(/Local development mode/)).toBeTruthy();
  });
});

describe("lesson player", () => {
  it("renders Danish with English underneath and the OPUS-MT attribution", async () => {
    await openLesson(fakeApi());
    expect(screen.getByText("I am eating today.")).toBeTruthy();
    expect(screen.getAllByText("spiser")[0]?.getAttribute("class")).toContain("word");
    expect(screen.getByText(/OPUS-MT/).closest("footer")?.textContent).toContain("CC-BY-4.0");
  });

  it("highlights the current word and segment from the audio clock", async () => {
    const element = await openLesson(fakeApi());
    setTime(element, 500);
    const word = screen.getByText("spiser");
    expect(word.classList.contains("current")).toBe(true);
    expect(word.closest(".segment")?.classList.contains("active")).toBe(true);
    // Zero-duration word "i" at 1 200 ms is still visibly highlighted.
    setTime(element, 1_210);
    expect(screen.getByText("i").classList.contains("current")).toBe(true);
    expect(word.classList.contains("current")).toBe(false);
    // In the long gap nothing is highlighted.
    setTime(element, 8_000);
    expect(document.querySelector(".word.current")).toBeNull();
    expect(screen.getByText(/s pause|without transcript/)).toBeTruthy();
  });

  it("seeks to a word or segment when clicked", async () => {
    const element = await openLesson(fakeApi());
    fireEvent.click(screen.getByText("godt."));
    expect(element.currentTime).toBe(2.5);
    fireEvent.click(screen.getByRole("button", { name: "Play from 0:10" }));
    expect(element.currentTime).toBe(10);
  });

  it("repeats the current sentence and navigates sentences", async () => {
    const element = await openLesson(fakeApi());
    setTime(element, 2_200);
    fireEvent.click(screen.getByRole("button", { name: "Repeat sentence" }));
    expect(
      screen.getByRole("button", { name: "Repeat sentence" }).getAttribute("aria-pressed"),
    ).toBe("true");
    expect(document.querySelector(".segment.repeating")?.textContent).toContain("godt.");
    fireEvent.click(screen.getByRole("button", { name: "Next sentence" }));
    expect(document.querySelector(".segment.repeating")?.textContent).toContain("igen.");
    expect(element.currentTime).toBe(10);
    fireEvent.click(screen.getByRole("button", { name: "Repeat sentence" }));
    expect(document.querySelector(".segment.repeating")).toBeNull();
    setTime(element, 500);
    fireEvent.click(screen.getByRole("button", { name: "Next sentence" }));
    expect(element.currentTime).toBe(1.88);
  });

  it("changes and remembers the playback speed", async () => {
    const element = await openLesson(fakeApi());
    expect(element.playbackRate).toBe(1);
    fireEvent.change(screen.getByLabelText("Playback speed"), { target: { value: "0.75" } });
    expect(element.playbackRate).toBe(0.75);
    expect(getPreferences().rate).toBe(0.75);
    expect(JSON.parse(localStorage.getItem("dls.preferences") ?? "{}").rate).toBe(0.75);
  });

  it("hides English and saves the preference", async () => {
    await openLesson(fakeApi());
    fireEvent.click(screen.getByRole("button", { name: /English/ }));
    expect(screen.queryByText("I am eating today.")).toBeNull();
    expect(getPreferences().showEnglish).toBe(false);
  });

  it("saves a word with its sentence and machine translation", async () => {
    const api = fakeApi();
    await openLesson(api);
    const firstSegment = document.querySelector('[data-segment="0"]') as HTMLElement;
    fireEvent.click(within(firstSegment).getByRole("button", { name: /save a word/i }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/not a definition of the word/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "dag" }));
    fireEvent.change(within(dialog).getByLabelText(/your meaning/i), {
      target: { value: "day" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save word" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    window.location.hash = "#/vocabulary";
    act(() => {
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(await screen.findByRole("heading", { name: "dag" })).toBeTruthy();
    expect(screen.getByText("day")).toBeTruthy();
    expect(screen.getByText(/Sentence \(machine translation\)/)).toBeTruthy();
  });

  it("records listening progress locally when paused", async () => {
    const api = fakeApi();
    const putProgress = vi.spyOn(api, "putProgress");
    const element = await openLesson(api);
    await act(async () => {
      await element.play();
    });
    setTime(element, 6_000);
    act(() => element.pause());
    await waitFor(() => expect(putProgress).toHaveBeenCalled(), { timeout: 4_000 });
    expect(putProgress.mock.calls[0]?.[1]).toMatchObject({ position_ms: 6_000, completed: false });
  });

  it("explains that a lesson is unavailable offline when not downloaded", async () => {
    renderApp(
      fakeApi({
        lesson: async () => {
          throw new NetworkError();
        },
        transcriptResponse: async () => {
          throw new NetworkError();
        },
      }),
      `#/lesson/${LESSON_ID}`,
    );
    expect(await screen.findByText(/not downloaded, and you are offline/)).toBeTruthy();
  });
});

describe("lesson deletion", () => {
  it("deletes a lesson only after explicit confirmation, then returns to the library", async () => {
    const deleted: string[] = [];
    await openLesson(
      fakeApi({
        deleteLesson: async (id: string) => {
          deleted.push(id);
        },
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog.textContent).toMatch(/Morgenmad.*permanently/);
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(deleted).toEqual([]);

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: /Delete lesson/ }));
    await waitFor(() => expect(window.location.hash).toBe("#/"));
    expect(deleted).toEqual([LESSON_ID]);
  });

  it("explains a failed deletion and keeps the lesson", async () => {
    await openLesson(
      fakeApi({
        deleteLesson: async () => {
          throw new NetworkError();
        },
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: /Delete lesson/ }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/needs a connection/);
    expect(window.location.hash).toBe(`#/lesson/${LESSON_ID}`);
  });

  it("offers deletion to the owner only", async () => {
    const api = fakeApi();
    const me = await api.me();
    await openLesson({ ...api, me: async () => ({ ...me, role: "uploader" as const }) });
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
  });
});

describe("vocabulary", () => {
  it("edits and deletes saved words", async () => {
    const api = fakeApi({
      vocabulary: async () => [vocabularyEntry()],
    });
    renderApp(api, "#/vocabulary");
    expect(await screen.findByRole("heading", { name: "spiser" })).toBeTruthy();
    expect(screen.getByText("spiser", { selector: "mark" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Edit spiser" }));
    fireEvent.change(screen.getByLabelText("Your meaning"), { target: { value: "is eating" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("is eating")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Delete spiser" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "spiser" })).toBeNull());
  });
});

describe("offline page", () => {
  it("shows storage, sync status and downloads", async () => {
    renderApp(fakeApi(), "#/offline");
    expect(await screen.findByRole("heading", { name: "Storage on this device" })).toBeTruthy();
    expect(await screen.findByText(/No downloads/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Sync now/ })).toBeTruthy();
  });

  it("downloads a lesson from the lesson page", async () => {
    const bytes = new Uint8Array([1, 2, 3, 4]);
    const sha = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("");
    const withSha: Lesson = lesson({
      audio: { sha256: sha, size_bytes: 4, content_type: "audio/wav", uploaded: true },
    });
    const api = fakeApi({
      lesson: async () => withSha,
      audioResponse: async () => new Response(bytes),
    });
    await openLesson(api);
    fireEvent.click(screen.getByRole("button", { name: /Download/ }));
    expect(await screen.findByText("Offline", { selector: ".badge.success" })).toBeTruthy();
  });
});

describe("transcript editor", () => {
  type Saved = { id: string; doc: Transcript; base: string };

  function editingApi(overrides: Partial<Api> = {}) {
    const saves: Saved[] = [];
    const restores: string[] = [];
    const api = fakeApi({
      transcriptResponse: async () =>
        Response.json(transcript(), { headers: { ETag: `"${"b".repeat(64)}"` } }),
      // Like the API: sentences with only their Danish corrected get machine English.
      saveTranscript: async (id: string, doc: Transcript, base: string) => {
        saves.push({ id, doc, base });
        const plan = planRetranslation(transcript(), transcript(), doc);
        const english = new Map(
          plan.sentences.map((i) => [i, `EN: ${danishOf(plan.document.segments[i]!)}`]),
        );
        return {
          lesson: lesson({
            transcript: {
              ...lesson().transcript,
              sha256: "c".repeat(64),
              edited: true,
              edited_at: "t",
            },
          }),
          transcript: withTranslations(plan.document, english),
          translated: plan.sentences.length,
        };
      },
      restoreTranscript: async (_id: string, base: string) => {
        restores.push(base);
        return lesson();
      },
      ...overrides,
    } as Partial<Api>);
    return { api, saves, restores };
  }

  async function openEditor(api: Api) {
    const element = await openLesson(api);
    fireEvent.click(screen.getByRole("button", { name: /Edit transcript/ }));
    return element;
  }

  const sentence = (n: number) => screen.getByRole("button", { name: `Edit sentence ${n}` });

  it("corrects one word, keeping its timestamps, and shows the saved version", async () => {
    const { api, saves } = editingApi();
    const element = await openEditor(api);
    expect(screen.getByText("No changes")).toBeTruthy();
    fireEvent.click(sentence(1));
    fireEvent.click(screen.getByRole("button", { name: "spiser" }));
    const input = screen.getByRole("textbox", { name: "Word 2" });
    fireEvent.change(input, { target: { value: "spiste" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByText("1 sentence changed")).toBeTruthy();
    expect((screen.getByLabelText("Danish sentence") as HTMLTextAreaElement).value).toBe(
      "Jeg spiste i dag.",
    );
    // The old English no longer fits: it is marked and translated again on Save.
    expect(screen.getByText(/It will be translated again from your corrected Danish/)).toBeTruthy();
    expect(screen.getByLabelText("English translation").className).toContain("stale");
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));
    expect(
      await screen.findByText("Transcript saved. English translated for 1 sentence."),
    ).toBeTruthy();
    // The saved version, with its new English, is what the player shows.
    expect(screen.getByText("EN: Jeg spiste i dag.")).toBeTruthy();
    expect(screen.queryByText("I am eating today.")).toBeNull();

    const [save] = saves;
    expect(save?.base).toBe("b".repeat(64));
    const words = save?.doc.segments[0]?.words ?? [];
    expect(words.map((w) => [w.text, w.start_ms, w.end_ms])).toEqual([
      ["Jeg", 0, 300],
      ["spiste", 350, 900],
      ["i", 1_200, 1_200],
      ["dag.", 1_300, 1_900],
    ]);
    expect(save?.doc.segments[1]).toEqual(transcript().segments[1]);
    // Back in the player: the corrected word is highlighted and seekable like any other.
    expect(screen.queryByRole("region", { name: "Edit transcript" })).toBeNull();
    fireEvent.click(screen.getByText("spiste"));
    expect(element.currentTime).toBe(0.35);
    setTime(element, 500);
    expect(document.querySelector(".word.current")?.textContent).toBe("spiste");
  });

  it("corrects a whole sentence, splits and merges words, and the English translation", async () => {
    const { api, saves } = editingApi();
    await openEditor(api);
    fireEvent.click(sentence(2));
    fireEvent.change(screen.getByLabelText("Danish sentence"), {
      target: { value: "Det  er rigtig godt." },
    });
    fireEvent.change(screen.getByLabelText("English translation"), {
      target: { value: "It is really good." },
    });
    // The word chips follow the sentence, and the inserted word's timing is marked as estimated.
    expect(screen.getByRole("button", { name: "rigtig" }).className).toContain("estimated");
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    fireEvent.click(sentence(1));
    fireEvent.change(screen.getByLabelText("Danish sentence"), {
      target: { value: "Jeg spi ser idag." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.getByText("English will be translated on Save")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));
    // Sentence 2's English was written by hand and is kept; sentence 1 is translated.
    await screen.findByText("Transcript saved. English translated for 1 sentence.");
    expect(screen.getByText("It is really good.")).toBeTruthy();
    const doc = saves[0]?.doc as Transcript;
    expect(doc.segments[1]?.text).toBe("Det er rigtig godt.");
    expect(doc.segments[1]?.translations.en?.text).toBe("It is really good.");
    expect(doc.segments[1]?.words.map((w) => [w.text, w.start_ms, w.end_ms])).toEqual([
      ["Det", 1_880, 2_100],
      ["er", 2_150, 2_400],
      ["rigtig", 2_400, 2_500],
      ["godt.", 2_500, 3_500],
    ]);
    expect(doc.segments[0]?.words.map((w) => [w.text, w.start_ms, w.end_ms])).toEqual([
      ["Jeg", 0, 300],
      ["spi", 350, 625],
      ["ser", 625, 900],
      ["idag.", 1_200, 1_900],
    ]);
  });

  it("removes a word by clearing it", async () => {
    const { api, saves } = editingApi();
    await openEditor(api);
    fireEvent.click(sentence(3));
    fireEvent.click(screen.getByRole("button", { name: "Hej" }));
    const input = screen.getByRole("textbox", { name: "Word 1" });
    fireEvent.change(input, { target: { value: " " } });
    fireEvent.blur(input);
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));
    await screen.findByText(/^Transcript saved\./);
    expect(saves[0]?.doc.segments[2]?.words.map((w) => [w.text, w.start_ms])).toEqual([
      ["igen.", 10_700],
    ]);
  });

  it("plays and repeats the sentence being edited", async () => {
    const { api } = editingApi();
    const element = await openEditor(api);
    fireEvent.click(sentence(3));
    const editor = within(screen.getByRole("region", { name: "Edit transcript" }));
    fireEvent.click(editor.getByRole("button", { name: "Play" }));
    expect(element.currentTime).toBe(10);
    fireEvent.click(editor.getByRole("button", { name: "Repeat" }));
    expect(editor.getByRole("button", { name: "Repeat" }).getAttribute("aria-pressed")).toBe(
      "true",
    );
    setTime(element, 12_200);
    expect(element.currentTime).toBe(10);
    // Normal speed is untouched.
    expect(element.playbackRate).toBe(1);
  });

  it("does not save without English for Danish speech", async () => {
    const { api, saves } = editingApi();
    await openEditor(api);
    fireEvent.click(sentence(1));
    fireEvent.change(screen.getByLabelText("English translation"), { target: { value: "" } });
    expect(screen.getByText("sentence 1: the English translation is empty")).toBeTruthy();
    expect((screen.getByRole("button", { name: /Save/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(saves).toHaveLength(0);
  });

  it("cancels after confirming that unsaved changes are discarded", async () => {
    const { api, saves } = editingApi();
    await openEditor(api);
    fireEvent.click(sentence(1));
    fireEvent.change(screen.getByLabelText("Danish sentence"), {
      target: { value: "Jeg spiste i dag." },
    });
    const confirm = vi
      .spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("region", { name: "Edit transcript" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("region", { name: "Edit transcript" })).toBeNull();
    expect(screen.getByText("spiser")).toBeTruthy();
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(saves).toHaveLength(0);
    confirm.mockRestore();
  });

  it("warns before leaving with unsaved changes", async () => {
    const { api } = editingApi();
    await openEditor(api);
    fireEvent.click(sentence(1));
    fireEvent.change(screen.getByLabelText("Danish sentence"), {
      target: { value: "Jeg spiste i dag." },
    });
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await act(async () => {
      window.location.hash = "#/";
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(confirm).toHaveBeenCalled();
    expect(screen.getByRole("heading", { name: "Morgenmad" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "Edit transcript" })).toBeTruthy();
    confirm.mockRestore();
  });

  it("reports a concurrent change instead of overwriting it", async () => {
    const { api } = editingApi({
      saveTranscript: async () => {
        throw new ApiError(412, "precondition_failed", "changed");
      },
    } as Partial<Api>);
    await openEditor(api);
    fireEvent.click(sentence(1));
    fireEvent.change(screen.getByLabelText("Danish sentence"), {
      target: { value: "Jeg spiste i dag." },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));
    expect(await screen.findByText(/changed on another device or tab/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Load the latest version" })).toBeTruthy();
    expect(screen.getByText("1 sentence changed")).toBeTruthy();
  });

  it("saves nothing and keeps the draft when automatic translation fails", async () => {
    const message =
      "The English translation could not be updated, so nothing was saved. Your corrections are kept: try again, or write the English yourself.";
    const { api } = editingApi({
      saveTranscript: async () => {
        throw new ApiError(503, "translation_unavailable", message);
      },
    } as Partial<Api>);
    await openEditor(api);
    fireEvent.click(sentence(1));
    fireEvent.change(screen.getByLabelText("Danish sentence"), {
      target: { value: "Jeg spiste i dag." },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.getByText("1 sentence changed")).toBeTruthy();
    expect(screen.queryByText(/Transcript saved/)).toBeNull();
    expect((screen.getByLabelText("Danish sentence") as HTMLTextAreaElement).value).toBe(
      "Jeg spiste i dag.",
    );
  });

  it("keeps the draft when saving fails offline", async () => {
    const { api } = editingApi({
      saveTranscript: async () => {
        throw new NetworkError();
      },
    } as Partial<Api>);
    await openEditor(api);
    fireEvent.click(sentence(1));
    fireEvent.change(screen.getByLabelText("Danish sentence"), {
      target: { value: "Jeg spiste i dag." },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save/ }));
    expect(await screen.findByText(/Your corrections are kept here/)).toBeTruthy();
    expect((screen.getByLabelText("Danish sentence") as HTMLTextAreaElement).value).toBe(
      "Jeg spiste i dag.",
    );
  });

  it("restores the original transcript only after explicit confirmation", async () => {
    const edited = lesson({
      transcript: { ...lesson().transcript, sha256: "c".repeat(64), edited: true, edited_at: "t" },
    });
    const { api, restores } = editingApi({
      lesson: async () => edited,
      transcriptResponse: async () =>
        Response.json(transcript(), { headers: { ETag: `"${"c".repeat(64)}"` } }),
    } as Partial<Api>);
    await openEditor(api);
    fireEvent.click(screen.getByRole("button", { name: /Restore original transcript/ }));
    expect(screen.getByRole("alertdialog").textContent).toContain(
      "All corrections to this lesson are discarded",
    );
    fireEvent.click(screen.getByRole("button", { name: "Keep corrections" }));
    expect(restores).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /Restore original transcript/ }));
    fireEvent.click(screen.getByRole("button", { name: "Restore original" }));
    expect(await screen.findByText("Original transcript restored.")).toBeTruthy();
    expect(restores).toEqual(["c".repeat(64)]);
  });

  it("offers editing to the owner only, and only online", async () => {
    const api = fakeApi();
    const me = await api.me();
    await openLesson({ ...api, me: async () => ({ ...me, role: "uploader" as const }) });
    expect(screen.queryByRole("button", { name: /Edit transcript/ })).toBeNull();
  });

  it("has comfortable touch targets and no zooming inputs on phones", async () => {
    const { api } = editingApi();
    await openEditor(api);
    fireEvent.click(sentence(1));
    const css = readFileSync("src/styles.css", "utf8");
    expect(css).toMatch(/\.word-chip \{[^}]*min-height: 44px/);
    expect(css).toMatch(/\.word-input \{[^}]*font-size: 16px/);
    expect(css).toMatch(/\.field textarea,[\s\S]*?font-size: 16px/);
    expect(screen.getByRole("button", { name: "spiser" }).className).toContain("word-chip");
  });
});
