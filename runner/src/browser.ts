/**
 * Playwright browser runner: captures console/page errors, network events,
 * redacted HAR, failure screenshot and trace. Writes NDJSON events to disk;
 * stdout remains reserved for the protocol response.
 */
import { appendFileSync, existsSync, readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { chromium, type BrowserContext } from "playwright";
import { redactValue } from "./logger.js";

export type BrowserTestPayload = {
  url: string;
  executionId: string;
  testId: string;
  artifactsDir: string;
  waitMs?: number;
};

type BrowserEvent = {
  ts: string;
  executionId: string;
  testId: string;
  source: "browser";
  kind: string;
  severity: string;
  message: string;
  payload?: Record<string, unknown>;
};

function safeString(value: unknown): string {
  return typeof value === "string" ? value : String(value ?? "");
}

export async function runBrowserTest(payload: BrowserTestPayload): Promise<Record<string, unknown>> {
  const url = String(payload?.url ?? "");
  const loopback = /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/.test(url);
  if (!payload || !loopback && !url.startsWith("file://")) {
    throw new Error("browser_test requires a loopback http:// or file:// url");
  }
  if (!/^[A-Za-z0-9_.:-]+$/.test(payload.executionId || "") || !/^[A-Za-z0-9_.:-]+$/.test(payload.testId || "")) {
    throw new Error("invalid executionId or testId");
  }
  const dir = String(payload.artifactsDir || "");
  const allowedRoot = process.env["ATA_ARTIFACTS"] || "/tmp/ata-artifacts";
  if (!dir || (dir !== allowedRoot && !dir.startsWith(allowedRoot + "/"))) {
    throw new Error("artifactsDir must be inside an approved sandbox artifact directory");
  }
  mkdirSync(dir, { recursive: true });
  const eventsFile = join(dir, "browser-events.jsonl");
  const harPath = join(dir, "har.har");
  const tracePath = join(dir, "trace.zip");
  const screenshotPath = join(dir, "failure.png");

  function emit(kind: string, severity: string, message: string, extra: Record<string, unknown> = {}) {
    const event = redactValue(undefined, {
      ts: new Date().toISOString(),
      executionId: payload.executionId,
      testId: payload.testId,
      source: "browser",
      kind,
      severity,
      message,
      payload: extra,
    }) as BrowserEvent;
    appendFileSync(eventsFile, `${JSON.stringify(event)}\n`, "utf8");
  }

  const browser = await chromium.launch({ headless: true, args: ["--no-sandbox"] });
  let context: BrowserContext | undefined;
  let consoleErrors = 0;
  let pageErrors = 0;
  let networkEvents = 0;
  try {
    context = await browser.newContext({
      recordHar: { path: harPath, mode: "full" },
      viewport: { width: 1280, height: 720 },
    });
    await context.tracing.start({ screenshots: true, snapshots: true });
    const page = await context.newPage();

    page.on("console", (msg) => {
      const text = safeString(msg.text()).slice(0, 2000);
      if (msg.type() === "error") {
        consoleErrors += 1;
        emit("console_error", "ERROR", text, { type: msg.type(), location: msg.location() });
      } else if (msg.type() === "warning") {
        emit("stdout", "WARNING", text, { type: msg.type(), location: msg.location() });
      }
    });
    page.on("pageerror", (err) => {
      pageErrors += 1;
      emit("page_error", "ERROR", safeString(err.message).slice(0, 2000), {
        name: err.name,
        stack_trace: safeString(err.stack).slice(0, 4000),
      });
    });
    page.on("request", (req) => {
      networkEvents += 1;
      emit("network_request", "INFO", `${req.method()} ${req.url()}`, {
        method: req.method(),
        url: req.url(),
        resource_type: req.resourceType(),
      });
    });
    page.on("response", (res) => {
      networkEvents += 1;
      const status = res.status();
      emit("network_response", status >= 400 ? "ERROR" : "INFO", `${status} ${res.request().method()} ${res.url()}`, {
        status,
        method: res.request().method(),
        url: res.url(),
        content_type: res.headers()["content-type"] || "",
      });
      // Response bodies are intentionally not captured.
    });
    page.on("requestfailed", (req) => {
      emit("network_response", "ERROR", `request failed ${req.method()} ${req.url()}: ${req.failure()?.errorText || "unknown"}`, {
        method: req.method(),
        url: req.url(),
        error: req.failure()?.errorText || "unknown",
      });
    });

    await page.goto(payload.url, { waitUntil: "domcontentloaded", timeout: 15_000 });
    await page.waitForTimeout(Math.min(Math.max(Number(payload.waitMs ?? 300), 0), 3000));

    const failed = consoleErrors > 0 || pageErrors > 0;
    if (failed) {
      await page.screenshot({ path: screenshotPath, fullPage: false }).catch(() => {});
    }
    await context.tracing.stop({ path: tracePath });
    await context.close();
    return {
      status: failed ? "failed" : "passed",
      consoleErrors,
      pageErrors,
      networkEvents,
      eventsFile,
      harPath: existsSync(harPath) ? harPath : undefined,
      screenshotPath: existsSync(screenshotPath) ? screenshotPath : undefined,
      tracePath: existsSync(tracePath) ? tracePath : undefined,
    };
  } finally {
    if (context) await context.close().catch(() => {});
    // Always scrub HAR before returning, including on goto timeout or browser errors.
    redactHar(harPath);
    await browser.close();
  }
}

/** Redact sensitive URLs, headers, query strings and bodies inside a HAR before persistence. */
export function redactHar(path: string): void {
  if (!existsSync(path)) return;
  try {
    const raw = readFileSync(path, "utf8");
    const har = JSON.parse(raw);
    const redacted = redactValue(undefined, har);
    writeFileSync(path, JSON.stringify(redacted), "utf8");
  } catch {
    // Unparseable HAR is discarded rather than kept with potential secrets.
    writeFileSync(path, "{}", "utf8");
  }
}
