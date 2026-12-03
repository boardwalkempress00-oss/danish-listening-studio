import { createRemoteJWKSet, type JWTPayload, type JWTVerifyGetKey, jwtVerify } from "jose";
import type { Config } from "./config.ts";
import { AppError } from "./errors.ts";

export const ACCESS_JWT_HEADER = "Cf-Access-Jwt-Assertion";
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

/**
 * owner: the learner (an allowed email). uploader: the local processor's service token.
 * monitor: the deployment and monitoring service token, limited to health and usage.
 */
export type Role = "owner" | "uploader" | "monitor";

export interface Principal {
  role: Role;
  /** Stable user key for per-user data (the owner's email); the client ID for uploaders. */
  subject: string;
}

export type KeyResolver = (teamDomain: string) => JWTVerifyGetKey;

const remoteKeySets = new Map<string, JWTVerifyGetKey>();

/** The team's Access signing keys, fetched and cached by jose (refreshed on unknown key IDs). */
export const remoteKeys: KeyResolver = (teamDomain) => {
  let keys = remoteKeySets.get(teamDomain);
  if (keys === undefined) {
    keys = createRemoteJWKSet(new URL(`https://${teamDomain}/cdn-cgi/access/certs`), {
      cooldownDuration: 30_000,
      cacheMaxAge: 600_000,
    });
    remoteKeySets.set(teamDomain, keys);
  }
  return keys;
};

function principalFor(payload: JWTPayload, config: Config): Principal {
  const email = payload.email;
  if (typeof email === "string" && email.length > 0) {
    const normalized = email.toLowerCase();
    if (config.allowedEmails.has(normalized)) {
      return { role: "owner", subject: normalized };
    }
    throw new AppError("forbidden", "This identity is not allowed.");
  }
  const clientId = payload.common_name;
  if (typeof clientId === "string" && config.uploaderClientIds.has(clientId)) {
    return { role: "uploader", subject: clientId };
  }
  if (typeof clientId === "string" && config.monitorClientIds.has(clientId)) {
    return { role: "monitor", subject: clientId };
  }
  throw new AppError("forbidden", "This identity is not allowed.");
}

/**
 * Verifies the Cloudflare Access JWT (RS256 signature against the team's keys, issuer,
 * audience, expiry). Identity headers such as Cf-Access-Authenticated-User-Email are never
 * trusted on their own. In the local environment only, DEV_AUTH_EMAIL replaces Access.
 */
export async function authenticate(
  request: Request,
  config: Config,
  resolveKeys: KeyResolver,
): Promise<Principal> {
  if (config.devAuthEmail !== null) {
    // Local development only: readConfig rejects DEV_AUTH_EMAIL in any other environment,
    // and as a second guard it is accepted only for requests to a loopback hostname.
    if (!LOOPBACK_HOSTS.has(new URL(request.url).hostname)) {
      throw new AppError(
        "forbidden",
        "Development authentication is only accepted on loopback addresses.",
      );
    }
    return { role: "owner", subject: config.devAuthEmail };
  }
  const token = request.headers.get(ACCESS_JWT_HEADER);
  if (token === null || token.length === 0) {
    throw new AppError("unauthenticated", "Authentication required.");
  }
  let payload: JWTPayload;
  try {
    ({ payload } = await jwtVerify(token, resolveKeys(config.teamDomain), {
      issuer: `https://${config.teamDomain}`,
      audience: config.audience,
      algorithms: ["RS256"],
      clockTolerance: 5,
      requiredClaims: ["exp", "iat"],
    }));
  } catch (error) {
    throw new AppError("unauthenticated", "Authentication required.", {
      cause: error instanceof Error ? error.name : "jwt verification failed",
    });
  }
  return principalFor(payload, config);
}
