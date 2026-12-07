/**
 * Client for the Worker API. Same origin only; the browser sends the Cloudflare Access
 * cookie. Redirects are not followed: Access answers an expired session with a redirect to
 * its login page, which is reported as `SessionExpiredError` so the app can ask the user to
 * sign in again instead of parsing an HTML page.
 */
import {
  API_PREFIX,
  CLIENT_HEADER,
  CONFIRM_DELETE_HEADER,
  type EditResult,
  type ErrorResponse,
  type Lesson,
  type Me,
  type Progress,
  type ProgressUpdate,
  type Transcript,
  type VocabularyEntry,
  type VocabularyUpdate,
} from "@dls/shared";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** The network is unreachable (offline, DNS, connection reset). */
export class NetworkError extends Error {
  constructor(message = "The server cannot be reached.") {
    super(message);
    this.name = "NetworkError";
  }
}

/** The Access session expired or is missing; a full page load signs in again. */
export class SessionExpiredError extends Error {
  constructor() {
    super("Your session has expired. Reload to sign in again.");
    this.name = "SessionExpiredError";
  }
}

export const CLIENT_NAME = "web";

export async function request(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const method = (init.method ?? "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    headers.set(CLIENT_HEADER, CLIENT_NAME);
  }
  let response: Response;
  try {
    response = await fetch(`${API_PREFIX}${path}`, {
      ...init,
      headers,
      credentials: "same-origin",
      redirect: "manual",
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    throw new NetworkError();
  }
  if (response.type === "opaqueredirect" || response.status === 401) {
    throw new SessionExpiredError();
  }
  if (!response.ok) {
    let code = "http_error";
    let message = `Request failed (${response.status}).`;
    try {
      const body = (await response.json()) as ErrorResponse;
      code = body.error.code;
      message = body.error.message;
    } catch {
      // Not a JSON error body (for example a proxy error page).
    }
    throw new ApiError(response.status, code, message);
  }
  return response;
}

async function json<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await request(path, init);
  return (await response.json()) as T;
}

function send(method: string, body: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

export const api = {
  me: () => json<Me>("/me"),
  /** All ready lessons, newest first (the API pages at most 500 per request). */
  lessons: async (): Promise<Lesson[]> => {
    const all: Lesson[] = [];
    for (let offset = 0; ; offset += 500) {
      const page = await json<{ lessons: Lesson[] }>(`/lessons?limit=500&offset=${offset}`);
      all.push(...page.lessons);
      if (page.lessons.length < 500) {
        return all;
      }
    }
  },
  lesson: (id: string) => json<Lesson>(`/lessons/${id}`),
  /** Deletes a lesson with its audio, transcript and progress (owner only; confirmed by ID). */
  deleteLesson: async (id: string) => {
    await request(`/lessons/${id}`, {
      method: "DELETE",
      headers: { [CONFIRM_DELETE_HEADER]: id },
    });
  },
  transcriptResponse: (id: string, signal?: AbortSignal) =>
    request(`/lessons/${id}/transcript`, signal === undefined ? {} : { signal }),
  /**
   * Saves a corrected transcript (owner only). `baseSha256` is the version it was edited from;
   * a newer version on the server makes this fail with 412 instead of overwriting it.
   */
  saveTranscript: (id: string, transcript: Transcript, baseSha256: string) =>
    json<EditResult>(`/lessons/${id}/transcript/edit`, {
      ...send("PUT", transcript),
      headers: { "Content-Type": "application/json", "If-Match": `"${baseSha256}"` },
    }),
  /** Restores the AI-generated transcript (owner only), discarding the corrections. */
  restoreTranscript: (id: string, baseSha256: string) =>
    json<Lesson>(`/lessons/${id}/transcript/edit`, {
      method: "DELETE",
      headers: { "If-Match": `"${baseSha256}"` },
    }),
  audioUrl: (id: string) => `${API_PREFIX}/lessons/${id}/audio`,
  audioResponse: (id: string, signal?: AbortSignal) =>
    request(`/lessons/${id}/audio`, signal === undefined ? {} : { signal }),
  progress: () => json<{ progress: Progress[] }>("/progress").then((r) => r.progress),
  putProgress: (id: string, update: ProgressUpdate) =>
    json<{ applied: boolean; progress: Progress }>(`/lessons/${id}/progress`, send("PUT", update)),
  vocabulary: () =>
    json<{ vocabulary: VocabularyEntry[] }>("/vocabulary").then((r) => r.vocabulary),
  putVocabulary: (id: string, update: VocabularyUpdate) =>
    json<{ applied: boolean; entry: VocabularyEntry }>(`/vocabulary/${id}`, send("PUT", update)),
  deleteVocabulary: async (id: string) => {
    await request(`/vocabulary/${id}`, { method: "DELETE" });
  },
};

export type Api = typeof api;
