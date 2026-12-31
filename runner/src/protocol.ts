/**
 * ATA runner JSON contract (v0.2 adds structured generated-spec execution).
 *
 * Transport: newline-delimited JSON over stdio (one request/response per line)
 * or a single JSON object via --request-json. No secrets.
 */

export const CONTRACT_VERSION = "0.2.0";
export const PROTOCOL_V1 = "ata-runner/v0";
export const PROTOCOL_V2 = "ata-runner/v0.2";
export const MAX_ID_LEN = 128;
export const MAX_ACTION_LEN = 64;
export const MAX_PAYLOAD_BYTES = 65_536;
export const MAX_LINE_BYTES = 256 * 1024;

const ACTION_RE = /^[a-z][a-z0-9_.:-]*$/;
const ACTIONS = new Set(["ping", "contract", "browser_test", "execute_spec", "monitor_browser"]);

export type RunnerRequest = {
  id: string;
  action: string;
  payload?: Record<string, unknown>;
};

export type RunnerError = { code: string; message: string; details?: unknown };
export type RunnerResponse = { id: string; ok: boolean; result?: Record<string, unknown>; error?: RunnerError };

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function validateRequest(raw: unknown): { ok: true; req: RunnerRequest } | { ok: false; id: string; error: RunnerError } {
  if (!isObject(raw)) return { ok: false, id: "", error: { code: "BAD_REQUEST", message: "request must be a JSON object" } };
  const id = raw["id"];
  const action = raw["action"];
  const payload = raw["payload"];

  if (typeof id !== "string" || id.length === 0 || id.length > MAX_ID_LEN) {
    return { ok: false, id: "", error: { code: "BAD_REQUEST", message: "id must be a non-empty string" } };
  }
  if (typeof action !== "string" || action.length === 0 || action.length > MAX_ACTION_LEN || !ACTION_RE.test(action)) {
    return { ok: false, id, error: { code: "BAD_REQUEST", message: "action is invalid" } };
  }
  if (payload !== undefined && !isObject(payload)) {
    return { ok: false, id, error: { code: "BAD_REQUEST", message: "payload must be an object" } };
  }
  if (payload !== undefined) {
    const size = Buffer.byteLength(JSON.stringify(payload), "utf8");
    if (size > MAX_PAYLOAD_BYTES) {
      return { ok: false, id, error: { code: "PAYLOAD_TOO_LARGE", message: "payload too large" } };
    }
  }
  const req: RunnerRequest = { id, action, ...(payload === undefined ? {} : { payload }) };
  return { ok: true, req };
}

export function handleRequest(raw: unknown): RunnerResponse {
  const v = validateRequest(raw);
  if (!v.ok) return { id: v.id, ok: false, error: v.error };
  const req = v.req;
  if (!ACTIONS.has(req.action)) {
    return { id: req.id, ok: false, error: { code: "UNKNOWN_ACTION", message: "unknown action" } };
  }
  switch (req.action) {
    case "ping":
      return { id: req.id, ok: true, result: { pong: true, version: CONTRACT_VERSION } };
    case "contract":
      return {
        id: req.id,
        ok: true,
        result: { contractVersion: CONTRACT_VERSION, actions: Array.from(ACTIONS.values()).sort() },
      };
    case "browser_test":
    case "execute_spec":
    case "monitor_browser":
      return { id: req.id, ok: false, error: { code: "ASYNC_ACTION", message: `${req.action} requires async dispatch` } };
    default:
      return { id: req.id, ok: false, error: { code: "UNKNOWN_ACTION", message: "unknown action" } };
  }
}
