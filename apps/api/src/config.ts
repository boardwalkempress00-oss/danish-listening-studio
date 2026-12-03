import { AppError } from "./errors.ts";

export interface Env {
  DB: D1Database;
  MEDIA: R2Bucket;
  ENVIRONMENT: string;
  APP_VERSION: string;
  ACCESS_TEAM_DOMAIN: string;
  ACCESS_AUD: string;
  ALLOWED_EMAILS: string;
  UPLOADER_CLIENT_IDS: string;
  MAX_AUDIO_BYTES: string;
  MAX_TRANSCRIPT_BYTES: string;
  MAX_STORAGE_BYTES: string;
}

export interface Config {
  environment: string;
  version: string;
  teamDomain: string;
  audience: string;
  allowedEmails: ReadonlySet<string>;
  uploaderClientIds: ReadonlySet<string>;
  maxAudioBytes: number;
  maxTranscriptBytes: number;
  maxStorageBytes: number;
}

const TEAM_DOMAIN = /^[a-z0-9][a-z0-9-]{0,62}\.cloudflareaccess\.com$/;

function list(value: string | undefined, lowercase: boolean): Set<string> {
  return new Set(
    (value ?? "")
      .split(",")
      .map((item) => (lowercase ? item.trim().toLowerCase() : item.trim()))
      .filter((item) => item.length > 0 && !item.startsWith("REPLACE")),
  );
}

function positive(value: string | undefined, name: string): number {
  const number = Number(value);
  if (!Number.isSafeInteger(number) || number <= 0) {
    throw new Error(`${name} must be a positive integer`);
  }
  return number;
}

/** Reads and validates the configuration. Fails closed: an incomplete setup serves nothing. */
export function readConfig(env: Env): Config {
  try {
    if (!TEAM_DOMAIN.test(env.ACCESS_TEAM_DOMAIN ?? "")) {
      throw new Error("ACCESS_TEAM_DOMAIN must be <team>.cloudflareaccess.com");
    }
    const audience = (env.ACCESS_AUD ?? "").trim();
    if (audience.length === 0 || audience.startsWith("REPLACE")) {
      throw new Error("ACCESS_AUD is not configured");
    }
    const allowedEmails = list(env.ALLOWED_EMAILS, true);
    if (allowedEmails.size === 0) {
      throw new Error("ALLOWED_EMAILS is not configured");
    }
    return {
      environment: env.ENVIRONMENT,
      version: env.APP_VERSION,
      teamDomain: env.ACCESS_TEAM_DOMAIN,
      audience,
      allowedEmails,
      uploaderClientIds: list(env.UPLOADER_CLIENT_IDS, false),
      maxAudioBytes: positive(env.MAX_AUDIO_BYTES, "MAX_AUDIO_BYTES"),
      maxTranscriptBytes: positive(env.MAX_TRANSCRIPT_BYTES, "MAX_TRANSCRIPT_BYTES"),
      maxStorageBytes: positive(env.MAX_STORAGE_BYTES, "MAX_STORAGE_BYTES"),
    };
  } catch (error) {
    throw new AppError("internal_error", "The service is not configured.", {
      cause: error instanceof Error ? error.message : "invalid configuration",
    });
  }
}
