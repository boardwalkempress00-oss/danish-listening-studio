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
  /** Service token client IDs allowed to read health and usage only (deployment checks). */
  MONITOR_CLIENT_IDS?: string;
  MAX_AUDIO_BYTES: string;
  MAX_TRANSCRIPT_BYTES: string;
  MAX_STORAGE_BYTES: string;
  /** Daily limit of Danish characters sent for automatic translation (Workers AI). */
  MAX_TRANSLATION_CHARACTERS_PER_DAY: string;
  /** Workers AI: translates corrected sentences. Absent locally. */
  AI?: Ai;
  /**
   * Local development only: a stand-in translator instead of Workers AI. Passed with
   * `wrangler dev --var`; any other environment with this variable set refuses to serve.
   */
  DEV_FAKE_TRANSLATION?: string;
  /**
   * Local development only: authenticates every request as this owner without Access.
   * Never defined in wrangler.jsonc; passed with `wrangler dev --var`. Any other environment
   * with this variable set refuses to serve.
   */
  DEV_AUTH_EMAIL?: string;
}

export interface Config {
  environment: string;
  version: string;
  teamDomain: string;
  audience: string;
  allowedEmails: ReadonlySet<string>;
  uploaderClientIds: ReadonlySet<string>;
  monitorClientIds: ReadonlySet<string>;
  maxAudioBytes: number;
  maxTranscriptBytes: number;
  maxStorageBytes: number;
  maxTranslationCharactersPerDay: number;
  /** Local development: use the stand-in translator. */
  fakeTranslation: boolean;
  /** Local development authentication identity (lowercased), or null. */
  devAuthEmail: string | null;
}

const TEAM_DOMAIN = /^[a-z0-9][a-z0-9-]{0,62}\.cloudflareaccess\.com$/;
const EMAIL = /^[^\s@,]{1,64}@[^\s@,]{1,253}$/;
export const LOCAL_ENVIRONMENT = "local";

/** The development identity. Fails closed outside the local environment. */
function devAuthEmail(env: Env): string | null {
  const value = (env.DEV_AUTH_EMAIL ?? "").trim().toLowerCase();
  if (value.length === 0) {
    return null;
  }
  if (env.ENVIRONMENT !== LOCAL_ENVIRONMENT) {
    throw new Error("DEV_AUTH_EMAIL is only allowed in the local environment");
  }
  if (!EMAIL.test(value)) {
    throw new Error("DEV_AUTH_EMAIL must be an email address");
  }
  return value;
}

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

/** The stand-in translator switch. Fails closed outside the local environment. */
function fakeTranslation(env: Env): boolean {
  const value = (env.DEV_FAKE_TRANSLATION ?? "").trim();
  if (value === "") return false;
  if (env.ENVIRONMENT !== LOCAL_ENVIRONMENT) {
    throw new Error("DEV_FAKE_TRANSLATION is only allowed in the local environment");
  }
  return true;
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
      monitorClientIds: list(env.MONITOR_CLIENT_IDS, false),
      maxAudioBytes: positive(env.MAX_AUDIO_BYTES, "MAX_AUDIO_BYTES"),
      maxTranscriptBytes: positive(env.MAX_TRANSCRIPT_BYTES, "MAX_TRANSCRIPT_BYTES"),
      maxStorageBytes: positive(env.MAX_STORAGE_BYTES, "MAX_STORAGE_BYTES"),
      maxTranslationCharactersPerDay: positive(
        env.MAX_TRANSLATION_CHARACTERS_PER_DAY,
        "MAX_TRANSLATION_CHARACTERS_PER_DAY",
      ),
      fakeTranslation: fakeTranslation(env),
      devAuthEmail: devAuthEmail(env),
    };
  } catch (error) {
    throw new AppError("internal_error", "The service is not configured.", {
      cause: error instanceof Error ? error.message : "invalid configuration",
    });
  }
}
