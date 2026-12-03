/**
 * Lesson identity, identical to tools/audio-processor (audio_processor.batch.lesson_identity):
 * `lesson_id` is the first 32 hex digits of the audio's SHA-256, and the transcript ID is
 * UUIDv5(LESSON_ID_NAMESPACE, "audio-sha256:<hex digest>").
 */

export const LESSON_ID_NAMESPACE = "0b4d0c1e-58a3-5e0a-9d55-6a3c1f2b7e41";
export const LESSON_ID_PATTERN = /^[0-9a-f]{32}$/;
export const SHA256_PATTERN = /^[0-9a-f]{64}$/;

export function isLessonId(value: string): boolean {
  return LESSON_ID_PATTERN.test(value);
}

export function lessonIdFor(audioSha256: string): string {
  if (!SHA256_PATTERN.test(audioSha256)) {
    throw new Error("audio SHA-256 must be 64 lowercase hex digits");
  }
  return audioSha256.slice(0, 32);
}

function hexToBytes(hex: string): Uint8Array {
  const bytes = new Uint8Array(hex.length / 2);
  for (let index = 0; index < bytes.length; index += 1) {
    bytes[index] = Number.parseInt(hex.slice(index * 2, index * 2 + 2), 16);
  }
  return bytes;
}

function bytesToHex(bytes: Uint8Array): string {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** RFC 9562 UUIDv5 (SHA-1 name-based). */
export async function uuid5(namespace: string, name: string): Promise<string> {
  const space = hexToBytes(namespace.replaceAll("-", ""));
  const text = new TextEncoder().encode(name);
  const input = new Uint8Array(space.length + text.length);
  input.set(space);
  input.set(text, space.length);
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-1", input)).slice(0, 16);
  digest[6] = ((digest[6] ?? 0) & 0x0f) | 0x50;
  digest[8] = ((digest[8] ?? 0) & 0x3f) | 0x80;
  const hex = bytesToHex(digest);
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export async function transcriptIdFor(audioSha256: string): Promise<string> {
  lessonIdFor(audioSha256); // validates the digest
  return uuid5(LESSON_ID_NAMESPACE, `audio-sha256:${audioSha256}`);
}

export async function sha256Hex(data: ArrayBuffer | Uint8Array<ArrayBuffer>): Promise<string> {
  return bytesToHex(new Uint8Array(await crypto.subtle.digest("SHA-256", data)));
}
