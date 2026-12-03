import { AppError } from "./errors.ts";

type Json = Record<string, unknown>;

const invalid = (message: string): AppError =>
  new AppError("invalid_request", message, { status: 422 });

/** Parses a JSON object body; requires Content-Type application/json and a size limit. */
export async function jsonBody(request: Request, maxBytes = 65_536): Promise<Json> {
  const type = (request.headers.get("Content-Type") ?? "").split(";")[0]?.trim().toLowerCase();
  if (type !== "application/json") {
    throw new AppError("unsupported_media_type", "Content-Type must be application/json.");
  }
  const text = await request.text();
  if (new TextEncoder().encode(text).length > maxBytes) {
    throw new AppError("payload_too_large", "Request body is too large.");
  }
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new AppError("invalid_request", "Request body is not valid JSON.");
  }
  if (typeof data !== "object" || data === null || Array.isArray(data)) {
    throw invalid("Request body must be a JSON object.");
  }
  return data as Json;
}

export function only(data: Json, keys: readonly string[], where = "body"): void {
  const unknown = Object.keys(data).filter((key) => !keys.includes(key));
  if (unknown.length > 0) {
    throw invalid(`${where}: unknown field(s): ${unknown.join(", ")}`);
  }
}

export function object(data: Json, key: string): Json {
  const value = data[key];
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw invalid(`${key} must be an object.`);
  }
  return value as Json;
}

export function text(data: Json, key: string, max: number): string {
  const value = data[key];
  if (typeof value !== "string" || value.trim().length === 0 || value.length > max) {
    throw invalid(`${key} must be a non-empty string of at most ${max} characters.`);
  }
  return value.trim();
}

export function optionalText(data: Json, key: string, max: number): string | null {
  const value = data[key];
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "string" || value.length > max) {
    throw invalid(`${key} must be a string of at most ${max} characters or null.`);
  }
  return value.trim() === "" ? null : value.trim();
}

export function pattern(data: Json, key: string, regex: RegExp): string {
  const value = data[key];
  if (typeof value !== "string" || !regex.test(value)) {
    throw invalid(`${key} has an invalid format.`);
  }
  return value;
}

export function integer(data: Json, key: string, min: number, max: number): number {
  const value = data[key];
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    throw invalid(`${key} must be an integer from ${min} to ${max}.`);
  }
  return value;
}

export function optionalInteger(data: Json, key: string, min: number, max: number): number | null {
  return data[key] === null || data[key] === undefined ? null : integer(data, key, min, max);
}

export function boolean(data: Json, key: string): boolean {
  const value = data[key];
  if (typeof value !== "boolean") {
    throw invalid(`${key} must be a boolean.`);
  }
  return value;
}

export { invalid };
