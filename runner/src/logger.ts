/**
 * Pino logger with shared ATA schema + redaction.
 */
import pino from "pino";

const SECRET_KEY_RE = /(secret|token|password|passwd|pwd|api[_-]?key|private[_-]?key|access[_-]?key|auth|cookie|session|credential|bearer|client[_-]?secret|jwt)/i;
const JWT_RE = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g;
const BEARER_RE = /\bBearer\s+[A-Za-z0-9\-._~+/]+=*/gi;
const KV_RE = /\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\b\s*([:=])\s*([^\s,;"']+)/gi;
const URL_CRED_RE = /\b([a-z][a-z0-9+.-]*:\/\/)([^/\s:@]+):([^@/\s]+)@/gi;
const URL_QUERY_SECRET_RE = /([?&](?:token|access_token|refresh_token|id_token|api[_-]?key|key|secret|client_secret|password|auth|authorization|sig|signature|code)=)([^&#\s]+)/gi;
const REDACTED = "[REDACTED]";

function redactString(value: string): string {
  return value
    .replace(URL_CRED_RE, `$1$2:${REDACTED}@`)
    .replace(URL_QUERY_SECRET_RE, `$1${REDACTED}`)
    .replace(BEARER_RE, `Bearer ${REDACTED}`)
    .replace(JWT_RE, REDACTED)
    .replace(KV_RE, `$1$2${REDACTED}`);
}

function redactValue(key: string | undefined, value: unknown, seen = new WeakSet<object>()): unknown {
  if (key && SECRET_KEY_RE.test(key)) return REDACTED;
  if (typeof value === "string") return redactString(value);
  if (Array.isArray(value)) {
    if (seen.has(value)) return "[circular]";
    seen.add(value);
    return value.map((v) => redactValue(undefined, v, seen));
  }
  if (value && typeof value === "object") {
    if (seen.has(value)) return "[circular]";
    seen.add(value);
    const out: Record<string, unknown> = {};
    const obj = value as Record<string, unknown>;
    const name = obj["name"] ?? obj["key"];
    const nameIsSecret = typeof name === "string" && SECRET_KEY_RE.test(name);
    for (const [k, v] of Object.entries(obj)) out[k] = nameIsSecret && k === "value" ? REDACTED : redactValue(k, v, seen);
    return out;
  }
  return value;
}

export function createLogger(component: string, logScope: "system" | "project_execution" = "system") {
  return pino({
    level: process.env["ATA_LOG_LEVEL"]?.toLowerCase() || "info",
    base: { component, log_scope: logScope },
    redact: {
      paths: [
        "password",
        "token",
        "secret",
        "authorization",
        "cookie",
        "set-cookie",
        "api_key",
        "apiKey",
        "*.password",
        "*.token",
        "*.secret",
        "*.authorization",
        "*.cookie",
        "*.set-cookie",
      ],
      censor: REDACTED,
    },
    formatters: {
      level(label) {
        return { severity: label.toUpperCase() };
      },
    },
    timestamp: () => `,"timestamp":"${new Date().toISOString()}"`,
    hooks: {
      logMethod(args, method) {
        const redacted = args.map((a) => (a && typeof a === "object" ? redactValue(undefined, a) : a)) as typeof args;
        return method.apply(this, redacted);
      },
    },
  });
}

export { REDACTED, redactValue };
