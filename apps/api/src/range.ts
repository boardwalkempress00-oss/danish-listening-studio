/** A satisfiable byte range: `offset` and `length` within the representation. */
export interface ByteRange {
  offset: number;
  length: number;
}

const SINGLE_RANGE = /^bytes=(\d*)-(\d*)$/;

/**
 * Parses an HTTP Range header for a representation of `size` bytes (RFC 9110, section 14).
 *
 * Returns null when the header is absent, malformed or asks for several ranges (the full
 * representation is then served, which the RFC allows), "unsatisfiable" when no requested
 * byte exists, and the clamped range otherwise.
 */
export function parseRange(
  header: string | null,
  size: number,
): ByteRange | "unsatisfiable" | null {
  if (header === null) {
    return null;
  }
  const match = SINGLE_RANGE.exec(header.trim());
  if (match === null) {
    return null;
  }
  const [, first = "", last = ""] = match;
  if (first === "" && last === "") {
    return null;
  }
  if (first === "") {
    const suffix = Number(last);
    if (suffix === 0 || size === 0) {
      return "unsatisfiable";
    }
    const length = Math.min(suffix, size);
    return { offset: size - length, length };
  }
  const start = Number(first);
  if (start >= size) {
    return "unsatisfiable";
  }
  const end = last === "" ? size - 1 : Math.min(Number(last), size - 1);
  if (end < start) {
    return null;
  }
  return { offset: start, length: end - start + 1 };
}
