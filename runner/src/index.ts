import { handleRequest, MAX_LINE_BYTES, validateRequest, type RunnerResponse, type RunnerRequest } from "./protocol.js";
import { runBrowserTest } from "./browser.js";
import { runSpec } from "./spec.js";
import { runMonitorBrowser } from "./monitor.js";

function respond(obj: RunnerResponse): void {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

function parseJson(line: string): unknown {
  return JSON.parse(line) as unknown;
}

async function dispatch(req: RunnerRequest): Promise<RunnerResponse> {
  if (req.action === "browser_test") {
    try {
      const result = await runBrowserTest(req.payload as never);
      return { id: req.id, ok: true, result };
    } catch (e) {
      return {
        id: req.id,
        ok: false,
        error: { code: "BROWSER_ERROR", message: (e as Error).message.slice(0, 500) },
      };
    }
  }
  if (req.action === "execute_spec") {
    try {
      const result = await runSpec(req.payload as never);
      return { id: req.id, ok: true, result };
    } catch (e) {
      return {
        id: req.id,
        ok: false,
        error: { code: "SPEC_ERROR", message: (e as Error).message.slice(0, 500) },
      };
    }
  }
  if (req.action === "monitor_browser") {
    try {
      const result = await runMonitorBrowser(req.payload as never);
      return { id: req.id, ok: true, result };
    } catch (e) {
      return {
        id: req.id,
        ok: false,
        error: { code: "MONITOR_ERROR", message: (e as Error).message.slice(0, 500) },
      };
    }
  }
  return handleRequest({ id: req.id, action: req.action, ...(req.payload ? { payload: req.payload } : {}) });
}

async function handleRaw(raw: unknown): Promise<RunnerResponse> {
  const v = validateRequest(raw);
  if (!v.ok) return { id: v.id, ok: false, error: v.error };
  return dispatch(v.req);
}

export async function main(argv = process.argv.slice(2)): Promise<void> {
  const jsonArg = argv.indexOf("--request-json");
  if (jsonArg !== -1) {
    const raw = argv[jsonArg + 1];
    if (typeof raw !== "string") {
      respond({ id: "", ok: false, error: { code: "BAD_REQUEST", message: "missing --request-json value" } });
      process.exitCode = 2;
      return;
    }
    if (Buffer.byteLength(raw, "utf8") > MAX_LINE_BYTES) {
      respond({ id: "", ok: false, error: { code: "PAYLOAD_TOO_LARGE", message: "request too large" } });
      process.exitCode = 2;
      return;
    }
    try {
      respond(await handleRaw(parseJson(raw)));
    } catch {
      respond({ id: "", ok: false, error: { code: "INVALID_JSON", message: "invalid JSON" } });
      process.exitCode = 2;
    }
    return;
  }

  // stdio NDJSON mode
  let buf = "";
  process.stdin.setEncoding("utf8");
  for await (const chunk of process.stdin) {
    buf += String(chunk);
    if (Buffer.byteLength(buf, "utf8") > MAX_LINE_BYTES && !buf.includes("\n")) {
      respond({ id: "", ok: false, error: { code: "PAYLOAD_TOO_LARGE", message: "request too large" } });
      buf = "";
      continue;
    }
    let idx: number;
    while ((idx = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, idx).trim();
      buf = buf.slice(idx + 1);
      if (!line) continue;
      if (Buffer.byteLength(line, "utf8") > MAX_LINE_BYTES) {
        respond({ id: "", ok: false, error: { code: "PAYLOAD_TOO_LARGE", message: "request too large" } });
        continue;
      }
      try {
        respond(await handleRaw(parseJson(line)));
      } catch {
        respond({ id: "", ok: false, error: { code: "INVALID_JSON", message: "invalid JSON" } });
      }
    }
  }
  const tail = buf.trim();
  if (tail) {
    if (Buffer.byteLength(tail, "utf8") > MAX_LINE_BYTES) {
      respond({ id: "", ok: false, error: { code: "PAYLOAD_TOO_LARGE", message: "request too large" } });
      return;
    }
    try {
      respond(await handleRaw(parseJson(tail)));
    } catch {
      respond({ id: "", ok: false, error: { code: "INVALID_JSON", message: "invalid JSON" } });
    }
  }
}

const isMain = typeof process.argv[1] === "string" && import.meta.url === `file://${process.argv[1]}`;
if (isMain) {
  main().catch(() => {
    respond({ id: "", ok: false, error: { code: "INTERNAL", message: "internal error" } });
    process.exitCode = 1;
  });
}
