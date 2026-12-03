import { describe, expect, it } from "vitest";
import { isLessonId, lessonIdFor, sha256Hex, transcriptIdFor } from "../src/index.ts";

// Reference values computed by tools/audio-processor (audio_processor.batch.lesson_identity).
const VECTORS = [
  {
    bytes: "a",
    sha256: "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb",
    lessonId: "ca978112ca1bbdcafac231b39a23dc4d",
    transcriptId: "fff22282-92cf-59da-afcd-825fc44d224d",
  },
  {
    bytes: "hello audio",
    sha256: "e4f0a15c6259946026541556ba400b40fd9c90a6a0774671efa8337b17ddadc2",
    lessonId: "e4f0a15c6259946026541556ba400b40",
    transcriptId: "adb154fa-d05c-5749-be83-b9c045a8b69c",
  },
];

describe("lesson identity", () => {
  it.each(VECTORS)("matches the Python processor for $bytes", async (vector) => {
    const digest = await sha256Hex(new TextEncoder().encode(vector.bytes));
    expect(digest).toBe(vector.sha256);
    expect(lessonIdFor(digest)).toBe(vector.lessonId);
    expect(await transcriptIdFor(digest)).toBe(vector.transcriptId);
  });

  it("rejects malformed digests and identifiers", async () => {
    expect(() => lessonIdFor("ABC")).toThrow("64 lowercase hex");
    await expect(transcriptIdFor("../etc/passwd")).rejects.toThrow();
    expect(isLessonId("ca978112ca1bbdcafac231b39a23dc4d")).toBe(true);
    for (const bad of ["", "../x", "CA978112CA1BBDCAFAC231B39A23DC4D", "a".repeat(33)]) {
      expect(isLessonId(bad)).toBe(false);
    }
  });
});
