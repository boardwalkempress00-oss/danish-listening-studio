import { createExecutionContext, waitOnExecutionContext } from "cloudflare:test";
import { env } from "cloudflare:workers";
import {
  CLIENT_HEADER,
  type LessonRegistration,
  lessonIdFor,
  sha256Hex,
  transcriptIdFor,
} from "@dls/shared";
import { exportJWK, generateKeyPair, type JWTPayload, SignJWT } from "jose";
import { vi } from "vitest";
import example from "../../../packages/shared/schemas/examples/transcript.v1.minimal.json";
import worker from "../src/index.ts";

export const TEAM = "dls-local.cloudflareaccess.com";
export const AUDIENCE = "local-test-audience";
export const OWNER = "owner@example.com";
export const UPLOADER = "uploader.access";
export const MONITOR = "monitor.access";

const { privateKey, publicKey } = await generateKeyPair("RS256", { extractable: true });
const otherKeys = await generateKeyPair("RS256", { extractable: true });
const jwk = { ...(await exportJWK(publicKey)), kid: "test-key", alg: "RS256", use: "sig" };
export const certsUrl = `https://${TEAM}/cdn-cgi/access/certs`;

const realFetch = globalThis.fetch;
export const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
  const url = input instanceof Request ? input.url : String(input);
  if (url === certsUrl) {
    return Response.json({ keys: [jwk] });
  }
  return realFetch(input, init);
});

export type Identity = "owner" | "uploader" | "monitor" | "stranger" | "none";

export async function token(
  claims: JWTPayload,
  options: {
    key?: "valid" | "other";
    expiresIn?: string | number;
    alg?: string;
    audience?: string;
    issuer?: string;
  } = {},
): Promise<string> {
  const builder = new SignJWT(claims)
    .setProtectedHeader({ alg: options.alg ?? "RS256", kid: "test-key" })
    .setIssuer(options.issuer ?? `https://${TEAM}`)
    .setAudience(options.audience ?? AUDIENCE)
    .setIssuedAt()
    .setExpirationTime(options.expiresIn ?? "5m");
  return builder.sign(options.key === "other" ? otherKeys.privateKey : privateKey);
}

const IDENTITY_CLAIMS: Record<Exclude<Identity, "none">, JWTPayload> = {
  owner: { email: OWNER, sub: "user-1" },
  uploader: { common_name: UPLOADER, sub: "" },
  monitor: { common_name: MONITOR, sub: "" },
  stranger: { email: "someone@example.com", sub: "user-2" },
};

export interface CallOptions {
  method?: string;
  as?: Identity;
  jwt?: string;
  headers?: Record<string, string>;
  json?: unknown;
  body?: BodyInit;
  /** Binding and variable overrides (strings, or binding stand-ins such as AI). */
  env?: Partial<Record<string, unknown>>;
  withoutClientHeader?: boolean;
  /** Request origin (default https://api.test); development authentication needs loopback. */
  origin?: string;
}

/** Sends a request through the Worker's fetch handler with a signed Access JWT. */
export async function call(path: string, options: CallOptions = {}): Promise<Response> {
  const headers = new Headers(options.headers);
  const identity = options.as ?? "owner";
  const jwt =
    options.jwt ?? (identity === "none" ? undefined : await token(IDENTITY_CLAIMS[identity]));
  if (jwt !== undefined) headers.set("Cf-Access-Jwt-Assertion", jwt);
  const method =
    options.method ?? (options.json === undefined && options.body === undefined ? "GET" : "PUT");
  if (
    !["GET", "HEAD"].includes(method) &&
    !headers.has(CLIENT_HEADER) &&
    !options.withoutClientHeader
  ) {
    headers.set(CLIENT_HEADER, "test");
  }
  let body = options.body;
  if (options.json !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(options.json);
  }
  const origin = options.origin ?? "https://api.test";
  const request = new Request(`${origin}${path}`, { method, headers, body: body ?? null });
  const context = createExecutionContext();
  const response = await worker.fetch(request, { ...env, ...options.env }, context);
  await waitOnExecutionContext(context);
  return response;
}

export interface Fixture {
  id: string;
  audio: Uint8Array<ArrayBuffer>;
  transcript: Uint8Array<ArrayBuffer>;
  registration: LessonRegistration;
}

type Doc = typeof example;

/** A lesson with synthetic audio bytes and a valid bilingual transcript for them. */
export async function fixture(
  seed: string = crypto.randomUUID(),
  options: { translate?: boolean; mutate?: (doc: Doc) => void; size?: number } = {},
): Promise<Fixture> {
  const audio = new TextEncoder().encode(
    seed.padEnd(options.size ?? 4096, "#"),
  ) as Uint8Array<ArrayBuffer>;
  const sha256 = await sha256Hex(audio);
  const doc = structuredClone(example) as Doc;
  doc.transcript_id = await transcriptIdFor(sha256);
  if (options.translate ?? true) {
    for (const segment of doc.segments) {
      if (/[\p{L}\p{N}]/u.test(segment.text)) {
        (segment.translations as Record<string, { text: string }>).en = {
          text: `EN ${segment.text}`,
        };
      }
    }
  }
  options.mutate?.(doc);
  const transcript = new TextEncoder().encode(JSON.stringify(doc)) as Uint8Array<ArrayBuffer>;
  return {
    id: lessonIdFor(sha256),
    audio,
    transcript,
    registration: {
      transcript_id: doc.transcript_id,
      title: `Lesson ${seed.slice(0, 40)}`,
      podcast: "Synthetic Podcast",
      episode: "1",
      profile_fingerprint: "958c53e09bfcc0ed",
      audio: { sha256, size_bytes: audio.length, content_type: "audio/mpeg", duration_ms: 4200 },
      transcript: { sha256: await sha256Hex(transcript), size_bytes: transcript.length },
    },
  };
}

export const register = (f: Fixture, as: Identity = "uploader"): Promise<Response> =>
  call(`/api/v1/lessons/${f.id}`, { as, json: f.registration });

export const uploadAudio = (
  f: Fixture,
  body: BodyInit = f.audio,
  headers: Record<string, string> = {},
) =>
  call(`/api/v1/lessons/${f.id}/audio`, {
    as: "uploader",
    method: "PUT",
    body,
    headers: { "Content-Type": "audio/mpeg", "Content-Length": String(f.audio.length), ...headers },
  });

export const uploadTranscript = (
  f: Fixture,
  body: BodyInit = f.transcript,
  headers: Record<string, string> = {},
) =>
  call(`/api/v1/lessons/${f.id}/transcript`, {
    as: "uploader",
    method: "PUT",
    body,
    headers: {
      "Content-Type": "application/json",
      "Content-Length": String(f.transcript.length),
      ...headers,
    },
  });

export const complete = (f: Fixture) =>
  call(`/api/v1/lessons/${f.id}/complete`, { as: "uploader", method: "POST" });

/** Registers, uploads and completes a lesson. */
export async function ingest(f: Fixture): Promise<void> {
  for (const step of [register, uploadAudio, uploadTranscript, complete]) {
    const response = await step(f);
    if (!response.ok) {
      throw new Error(`ingest failed: ${response.status} ${await response.text()}`);
    }
  }
}

export async function errorCode(response: Response): Promise<string> {
  const body = (await response.json()) as { error: { code: string } };
  return body.error.code;
}
