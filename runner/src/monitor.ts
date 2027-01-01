/**
 * Development-time browser monitoring action (Phase 9).
 *
 * Streams console errors/warnings, page errors and HTTP exchanges to a redacted
 * NDJSON file inside ATA_ARTIFACTS while keeping stdout reserved for protocol JSON.
 * No HAR, trace, request bodies, cookies or auth headers are recorded.
 */
import { appendFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { chromium, type BrowserContext } from "playwright";
import { redactValue } from "./logger.js";

export type MonitorBrowserPayload = {
  url: string;
  executionId: string;
  testId: string;
  artifactsDir: string;
  correlationId?: string;
  durationMs?: number;
  reloadIntervalMs?: number;
};

const LOOPBACK_HTTP = /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/;
const SAFE_ID = /^[A-Za-z0-9_.:-]+$/;

function cleanUrl(raw: string): { url: string; path: string } {
  try {
    const u = new URL(raw);
    return { url: `${u.origin}${u.pathname}`, path: u.pathname || "/" };
  } catch {
    return { url: "", path: "" };
  }
}

export async function runMonitorBrowser(payload: MonitorBrowserPayload): Promise<Record<string, unknown>> {
  const url = String(payload?.url ?? "");
  if (!LOOPBACK_HTTP.test(url)) {
    throw new Error("monitor_browser requires a loopback http:// url");
  }
  if (!SAFE_ID.test(payload.executionId || "") || !SAFE_ID.test(payload.testId || "")) {
    throw new Error("invalid executionId or testId");
  }
  const dir = String(payload.artifactsDir || "");
  const allowedRoot = process.env["ATA_ARTIFACTS"] || "/tmp/ata-artifacts";
  if (!dir || (dir !== allowedRoot && !dir.startsWith(allowedRoot + "/"))) {
    throw new Error("artifactsDir must be inside an approved sandbox artifact directory");
  }
  const corr =
    typeof payload.correlationId === "string" && SAFE_ID.test(payload.correlationId) ? payload.correlationId : "monitor";
  mkdirSync(dir, { recursive: true });
  const eventsFile = join(dir, "monitor-events.jsonl");

  function emit(kind: string, severity: string, message: string, extra: Record<string, unknown> = {}): void {
    try {
      // Build fresh object per event so redactValue's WeakSet never flags shared references.
      const ev = redactValue(undefined, {
        ts: new Date().toISOString(),
        executionId: payload.executionId,
        testId: payload.testId,
        correlationId: corr,
        source: "browser",
        kind,
        severity,
        message: String(message).slice(0, 2000),
        payload: { ...extra },
      });
      appendFileSync(eventsFile, `${JSON.stringify(ev)}\n`, "utf8");
    } catch {
      // Monitoring must never crash the observed app or runner protocol loop.
    }
  }

  const browser = await chromium.launch({ headless: true, args: ["--no-sandbox"] });
  let context: BrowserContext | undefined;
  let stopped = false;
  const onStop = () => {
    stopped = true;
  };
  process.on("SIGTERM", onStop);
  process.on("SIGINT", onStop);
  let consoleErrors = 0;
  let pageErrors = 0;
  let httpExchanges = 0;
  try {
    context = await browser.newContext({
      viewport: { width: 1280, height: 720 },
      serviceWorkers: "block",
    });
    // Enforce loopback-only navigation/subresources even outside bwrap (attached mode).
    await context.route("**/*", (route) => {
      const u = route.request().url();
      if (LOOPBACK_HTTP.test(u) || u.startsWith("data:") || u.startsWith("blob:")) {
        return route.continue();
      }
      return route.abort();
    });
    const page = await context.newPage();
    const starts = new Map<unknown, number>();

    page.on("console", (msg) => {
      const type = msg.type();
      if (type !== "error" && type !== "warning") return;
      if (type === "error") consoleErrors += 1;
      const loc = msg.location();
      const cleanLoc = cleanUrl(loc.url || "");
      emit("console_error", type === "warning" ? "WARNING" : "ERROR", msg.text(), {
        type,
        location: { url: cleanLoc.url, lineNumber: loc.lineNumber, columnNumber: loc.columnNumber },
      });
    });
    page.on("pageerror", (err) => {
      pageErrors += 1;
      emit("page_error", "ERROR", err.message, {
        name: err.name,
        stack_trace: String(err.stack || "").slice(0, 4000),
      });
    });
    page.on("request", (req) => {
      starts.set(req, Date.now());
    });
    page.on("response", (res) => {
      const req = res.request();
      const started = starts.get(req) ?? Date.now();
      starts.delete(req);
      const clean = cleanUrl(req.url());
      const status = res.status();
      httpExchanges += 1;
      emit("http_exchange", status >= 500 ? "ERROR" : "INFO", `${req.method()} ${clean.path} -> ${status}`, {
        method: req.method(),
        path: clean.path,
        url: clean.url,
        status_code: status,
        duration_ms: Date.now() - started,
        content_type: res.headers()["content-type"] || "",
        resource_type: req.resourceType(),
        initiator: "browser",
      });
    });
    page.on("requestfailed", (req) => {
      const started = starts.get(req) ?? Date.now();
      starts.delete(req);
      if (!LOOPBACK_HTTP.test(req.url())) return; // policy-blocked non-loopback request never hit app
      const clean = cleanUrl(req.url());
      if (!clean.path) return;
      httpExchanges += 1;
      emit("http_exchange", "ERROR", `${req.method()} ${clean.path} failed`, {
        method: req.method(),
        path: clean.path,
        url: clean.url,
        status_code: null,
        duration_ms: Date.now() - started,
        error: req.failure()?.errorText || "request failed",
        resource_type: req.resourceType(),
        initiator: "browser",
      });
    });

    try {
      await page.goto(url, { waitUntil: "domcontentloaded", timeout: 15_000 });
    } catch (e) {
      emit("console_error", "WARNING", `initial navigation did not complete: ${(e as Error).message.slice(0, 200)}`, {
        type: "navigation",
      });
    }

    const durationMs = Math.min(Math.max(Number(payload.durationMs ?? 3_600_000) || 3_600_000, 100), 7_200_000);
    const reloadMs = Math.max(Number(payload.reloadIntervalMs ?? 0) || 0, 0);
    const deadline = Date.now() + durationMs;
    let lastReload = Date.now();
    while (!stopped && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 200));
      if (reloadMs >= 1000 && Date.now() - lastReload >= reloadMs && !stopped) {
        lastReload = Date.now();
        await page.reload({ waitUntil: "domcontentloaded", timeout: 10_000 }).catch(() => undefined);
      }
    }
  } finally {
    process.removeListener("SIGTERM", onStop);
    process.removeListener("SIGINT", onStop);
    if (context) await context.close().catch(() => undefined);
    await browser.close().catch(() => undefined);
  }

  return { status: "completed", eventsFile, consoleErrors, pageErrors, httpExchanges };
}
