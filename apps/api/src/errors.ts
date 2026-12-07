import type { ErrorCode } from "@dls/shared";

const STATUS: Record<ErrorCode, number> = {
  unauthenticated: 401,
  forbidden: 403,
  not_found: 404,
  method_not_allowed: 405,
  invalid_request: 400,
  conflict: 409,
  gone: 410,
  length_required: 411,
  payload_too_large: 413,
  unsupported_media_type: 415,
  range_not_satisfiable: 416,
  integrity_mismatch: 422,
  translation_incomplete: 422,
  translation_unavailable: 503,
  translation_limit_exceeded: 429,
  lesson_incomplete: 409,
  quota_exceeded: 507,
  precondition_failed: 412,
  precondition_required: 428,
  internal_error: 500,
};

/** An expected failure with a stable code. `cause` is logged, never returned to clients. */
export class AppError extends Error {
  readonly status: number;

  constructor(
    readonly code: ErrorCode,
    message: string,
    readonly extra: {
      details?: string[];
      cause?: string;
      status?: number;
      headers?: Record<string, string>;
    } = {},
  ) {
    super(message);
    this.status = extra.status ?? STATUS[code];
  }
}

export const notFound = (what = "Resource"): AppError =>
  new AppError("not_found", `${what} not found.`);
