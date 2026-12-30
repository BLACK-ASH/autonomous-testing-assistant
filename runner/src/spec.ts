/**
 * Runner protocol v0.2: structured generated-spec executor.
 *
 * Executes a closed vocabulary of HTTP and browser steps with assertions,
 * bounded timeouts and response sizes. Never evaluates generated code or shell.
 */
import { appendFileSync, existsSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { chromium, type BrowserContext, type Page } from "playwright";
import { redactValue } from "./logger.js";
import { redactHar } from "./browser.js";
import { PROTOCOL_V2 } from "./protocol.js";

export const SPEC_SCHEMA_VERSION = "1.0.0";
export const MAX_STEPS = 12;
export const MAX_ASSERTIONS = 24;
export const MAX_BODY_BYTES = 16_384;
export const MAX_RESPONSE_BYTES = 65_536;
export const MAX_TIMEOUT_MS = 30_000;
const BLOCKED_PORTS = new Set([80, 3000, 4000, 6379, 8001, 8100, 3100, 27017]);
const METHODS = new Set(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]);
const ACTIONS = new Set(["http_request", "browser_open", "browser_wait"]);
const HEADERS = new Set(["accept", "content-type", "x-api-token", "x-legacy-token", "x-requested-with"]);
const ASSERTION_TYPES = new Set([
  "status_code", "json_path", "body_contains", "content_type_contains",
  "text_contains", "console_error_count", "page_error_count", "url_contains",
]);
const OPS = new Set(["eq", "contains", "not_contains", "exists", "not_exists", "lte", "gte"]);
const ID_RE = /^[A-Za-z0-9_.:-]+$/;
const PATH_RE = /^\/[A-Za-z0-9_./:@?&=%-]*$/;
const SELECTOR_RE = /^(body|#[A-Za-z][A-Za-z0-9_-]*|\.[A-Za-z][A-Za-z0-9_-]*|[a-z][a-z0-9]*)$/;

export type SpecPayload = {
  protocol: string;
  baseUrl: string;
  executionId: string;
  testId: string;
  artifactsDir: string;
  specId?: string;
  spec: Record<string, unknown>;
  limits?: Record<string, unknown>;
};

type Assertion = Record<string, unknown>;
type Step = Record<string, unknown>;
type HttpState = { status: number; headers: Record<string, string>; text: string; json: unknown } | null;
type AssertionResult = { type: string; passed: boolean; expected: unknown; actual: unknown; message?: string };
type StepResult = { index: number; id: string; action: string; status: string; duration_ms: number; assertions: AssertionResult[]; error?: string };

function obj(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function fail(message: string): never {
  throw new Error(message);
}

export function validateSpecPayload(p: SpecPayload): { baseUrl: string; port: number; spec: Record<string, unknown>; timeoutMs: number; maxResponseBytes: number } {
  if (!obj(p)) fail("execute_spec requires an object payload");
  if (p.protocol !== PROTOCOL_V2) fail(`execute_spec requires protocol ${PROTOCOL_V2}`);
  if (!/^[A-Za-z0-9_.:-]+$/.test(String(p.executionId || "")) || !/^[A-Za-z0-9_.:-]+$/.test(String(p.testId || ""))) {
    fail("invalid executionId or testId");
  }
  const allowedRoot = process.env["ATA_ARTIFACTS"] || "/tmp/ata-artifacts";
  const dir = String(p.artifactsDir || "");
  if (!dir || (dir !== allowedRoot && !dir.startsWith(allowedRoot + "/"))) fail("artifactsDir outside approved sandbox directory");
  let base: URL;
  try {
    base = new URL(String(p.baseUrl || ""));
  } catch {
    fail("invalid baseUrl");
  }
  const port = Number(base.port);
  if (base.protocol !== "http:" || !["127.0.0.1", "localhost"].includes(base.hostname) || !Number.isInteger(port) || BLOCKED_PORTS.has(port)) {
    fail("baseUrl must be loopback http with a non-blocked port");
  }
  const spec = p.spec;
  if (!obj(spec) || spec["schema_version"] !== SPEC_SCHEMA_VERSION) fail("unsupported spec schema_version");
  if (spec["kind"] !== "api_step_test" && spec["kind"] !== "browser_step_test") fail("unsupported spec kind");
  const steps = spec["steps"];
  if (!Array.isArray(steps) || steps.length < 1 || steps.length > MAX_STEPS) fail("invalid steps count");
  const topAssertions = spec["assertions"];
  if (!Array.isArray(topAssertions) || topAssertions.length > MAX_ASSERTIONS) fail("invalid assertions count");
  for (const a of [...topAssertions, ...steps.flatMap((s) => (obj(s) && Array.isArray(s["assertions"]) ? s["assertions"] : []))]) {
    validateAssertion(a);
  }
  for (const s of steps) validateStep(s);
  const limits = obj(p.limits) ? p.limits : {};
  const specLimits = obj(spec["limits"]) ? spec["limits"] : {};
  const timeoutMs = clampInt(limits["timeout_ms"] ?? specLimits["timeout_ms"] ?? 15_000, 100, MAX_TIMEOUT_MS);
  const maxResponseBytes = clampInt(limits["max_response_bytes"] ?? specLimits["max_response_bytes"] ?? MAX_RESPONSE_BYTES, 1024, 262_144);
  return { baseUrl: `${base.protocol}//${base.hostname}:${port}`, port, spec, timeoutMs, maxResponseBytes };
}

function clampInt(value: unknown, min: number, max: number): number {
  const n = Number(value);
  if (!Number.isFinite(n)) return min;
  return Math.min(max, Math.max(min, Math.floor(n)));
}

function validateAssertion(a: unknown): void {
  if (!obj(a)) fail("assertion must be an object");
  const type = String(a["type"] || "");
  if (!ASSERTION_TYPES.has(type)) fail(`unsupported assertion type: ${type}`);
  const op = String(a["op"] ?? "eq");
  if (!OPS.has(op)) fail(`unsupported assertion op: ${op}`);
  if ("selector" in a && (typeof a["selector"] !== "string" || !SELECTOR_RE.test(a["selector"]))) fail("invalid assertion selector");
  if ("path" in a && (typeof a["path"] !== "string" || !/^[A-Za-z0-9_.-]+$/.test(a["path"]))) fail("invalid json_path");
  if ("expected" in a && a["expected"] !== null && a["expected"] !== undefined) {
    const e = a["expected"];
    if (!(typeof e === "string" || typeof e === "number" || typeof e === "boolean") || (typeof e === "string" && e.length > 1024)) {
      fail("invalid expected value");
    }
  }
}

function validateStep(s: unknown): void {
  if (!obj(s)) fail("step must be an object");
  const action = String(s["action"] || "");
  if (!ACTIONS.has(action)) fail(`unsupported step action: ${action}`);
  if (typeof s["id"] !== "string" || !ID_RE.test(s["id"])) fail("invalid step id");
  const assertions = s["assertions"] ?? [];
  if (!Array.isArray(assertions) || assertions.length > MAX_ASSERTIONS) fail("invalid step assertions");
  if (action === "http_request") {
    if (!METHODS.has(String(s["method"]))) fail("invalid http method");
    if (typeof s["path"] !== "string" || !PATH_RE.test(s["path"]) || s["path"].split("/").includes("..")) fail("invalid http path");
    if (s["headers"] !== undefined) {
      if (!obj(s["headers"]) || Object.keys(s["headers"]).length > 12) fail("invalid headers");
      for (const [k, v] of Object.entries(s["headers"])) {
        if (!HEADERS.has(k.toLowerCase()) || typeof v !== "string" || v.length > 512 || /[\r\n]/.test(v)) fail(`disallowed header: ${k}`);
      }
    }
    if (s["body"] !== undefined && s["raw_body"] !== undefined) fail("body and raw_body are mutually exclusive");
    if (s["body"] !== undefined && (!obj(s["body"]) || Buffer.byteLength(JSON.stringify(s["body"]), "utf8") > MAX_BODY_BYTES)) fail("invalid body");
    if (s["raw_body"] !== undefined && (typeof s["raw_body"] !== "string" || Buffer.byteLength(s["raw_body"], "utf8") > MAX_BODY_BYTES)) fail("invalid raw_body");
  } else if (action === "browser_open") {
    if (typeof s["path"] !== "string" || !PATH_RE.test(s["path"]) || s["path"].split("/").includes("..")) fail("invalid browser path");
  } else if (action === "browser_wait") {
    const w = Number(s["wait_ms"] ?? 0);
    if (!Number.isFinite(w) || w < 0 || w > 3000) fail("invalid wait_ms");
  }
}

function jsonPath(root: unknown, path: string): unknown {
  let cur: unknown = root;
  for (const part of path.split(".")) {
    if (cur === null || cur === undefined) return undefined;
    if (Array.isArray(cur)) {
      const idx = Number(part);
      cur = Number.isInteger(idx) ? cur[idx] : undefined;
    } else if (obj(cur)) {
      cur = cur[part];
    } else {
      return undefined;
    }
  }
  return cur;
}

async function evalAssertion(a: Assertion, ctx: { http: HttpState; page: Page | null; consoleErrors: number; pageErrors: number }): Promise<AssertionResult> {
  const type = String(a["type"]);
  const op = String(a["op"] ?? "eq");
  const expected = a["expected"];
  let actual: unknown = null;
  if (type === "status_code") actual = ctx.http?.status ?? null;
  else if (type === "json_path") actual = jsonPath(ctx.http?.json, String(a["path"] || ""));
  else if (type === "body_contains") actual = ctx.http?.text ?? "";
  else if (type === "content_type_contains") actual = String(ctx.http?.headers["content-type"] || "");
  else if (type === "console_error_count") actual = ctx.consoleErrors;
  else if (type === "page_error_count") actual = ctx.pageErrors;
  else if (type === "url_contains") actual = ctx.page ? ctx.page.url() : "";
  else if (type === "text_contains") {
    const selector = String(a["selector"] || "body");
    const el = ctx.page ? ctx.page.locator(selector).first() : null;
    actual = el ? await el.textContent({ timeout: 1000 }).catch(() => null) : null;
  }
  let passed = false;
  if (op === "eq") passed = actual === expected;
  else if (op === "contains") passed = typeof actual === "string" && String(expected) !== "" && actual.includes(String(expected));
  else if (op === "not_contains") passed = typeof actual === "string" && !actual.includes(String(expected));
  else if (op === "exists") passed = actual !== undefined && actual !== null;
  else if (op === "not_exists") passed = actual === undefined || actual === null;
  else if (op === "lte") passed = typeof actual === "number" && typeof expected === "number" && actual <= expected;
  else if (op === "gte") passed = typeof actual === "number" && typeof expected === "number" && actual >= expected;
  return {
    type,
    passed,
    expected: expected ?? null,
    actual: typeof actual === "string" ? actual.slice(0, 512) : actual ?? null,
    ...(passed ? {} : { message: `${type}${a["path"] ? ":" + String(a["path"]) : ""} expected ${op} ${String(expected)} got ${String(actual)}` }),
  };
}

export async function runSpec(raw: SpecPayload): Promise<Record<string, unknown>> {
  const v = validateSpecPayload(raw);
  const spec = v.spec;
  const steps = spec["steps"] as Step[];
  const topAssertions = spec["assertions"] as Assertion[];
  const artifactsDir = String(raw.artifactsDir);
  mkdirSync(artifactsDir, { recursive: true });
  const eventsFile = join(artifactsDir, "browser-events.jsonl");
  const harPath = join(artifactsDir, "har.har");
  const tracePath = join(artifactsDir, "trace.zip");
  const screenshotPath = join(artifactsDir, "failure.png");
  const started = Date.now();
  let consoleErrors = 0;
  let pageErrors = 0;
  let networkEvents = 0;
  let browser: Awaited<ReturnType<typeof chromium.launch>> | null = null;
  let context: BrowserContext | null = null;
  let page: Page | null = null;

  function emit(kind: string, severity: string, message: string, extra: Record<string, unknown> = {}) {
    const event = redactValue(undefined, {
      ts: new Date().toISOString(),
      executionId: raw.executionId,
      testId: raw.testId,
      source: "browser",
      kind,
      severity,
      message,
      payload: extra,
    }) as Record<string, unknown>;
    appendFileSync(eventsFile, `${JSON.stringify(event)}\n`, "utf8");
  }

  async function ensureBrowser() {
    if (page) return page;
    browser = await chromium.launch({ headless: true, args: ["--no-sandbox"] });
    context = await browser.newContext({ recordHar: { path: harPath, mode: "full" }, viewport: { width: 1280, height: 720 } });
    await context.tracing.start({ screenshots: true, snapshots: true });
    page = await context.newPage();
    page.on("console", (msg) => {
      const text = String(msg.text()).slice(0, 2000);
      if (msg.type() === "error") { consoleErrors += 1; emit("console_error", "ERROR", text, { type: msg.type(), location: msg.location() }); }
      else if (msg.type() === "warning") emit("stdout", "WARNING", text, { type: msg.type(), location: msg.location() });
    });
    page.on("pageerror", (err) => {
      pageErrors += 1;
      emit("page_error", "ERROR", String(err.message).slice(0, 2000), { name: err.name, stack_trace: String(err.stack).slice(0, 4000) });
    });
    page.on("request", (req) => { networkEvents += 1; emit("network_request", "INFO", `${req.method()} ${req.url()}`, { method: req.method(), url: req.url() }); });
    page.on("response", (res) => {
      networkEvents += 1;
      emit("network_response", res.status() >= 400 ? "ERROR" : "INFO", `${res.status()} ${res.request().method()} ${res.url()}`, {
        status: res.status(), method: res.request().method(), url: res.url(), content_type: res.headers()["content-type"] || "",
      });
    });
    page.on("requestfailed", (req) => emit("network_response", "ERROR", `request failed ${req.method()} ${req.url()}: ${req.failure()?.errorText || "unknown"}`, { error: req.failure()?.errorText || "unknown" }));
    return page;
  }

  const results: StepResult[] = [];
  let http: HttpState = null;
  let timedOut = false;
  const deadline = Date.now() + v.timeoutMs;
  try {
    for (let i = 0; i < steps.length; i += 1) {
      const step = steps[i];
      const s0 = Date.now();
      const action = String(step["action"]);
      const assertionResults: AssertionResult[] = [];
      let stepError: string | undefined;
      try {
        if (Date.now() > deadline) { timedOut = true; throw new Error("spec timeout exceeded"); }
        if (action === "http_request") {
          const stepTimeout = Math.min(clampInt(step["timeout_ms"] ?? v.timeoutMs, 100, 15_000), Math.max(100, deadline - Date.now()));
          const url = `${v.baseUrl}${String(step["path"])}`;
          const headers: Record<string, string> = { Accept: "application/json,*/*", ...(step["headers"] as Record<string, string> | undefined) };
          let body: string | undefined;
          if (step["body"] !== undefined) { headers["Content-Type"] = headers["Content-Type"] || "application/json"; body = JSON.stringify(step["body"]); }
          else if (step["raw_body"] !== undefined) body = String(step["raw_body"]);
          const response = await fetch(url, { method: String(step["method"]), headers, body, redirect: "manual", signal: AbortSignal.timeout(stepTimeout) });
          const text = (await response.text()).slice(0, v.maxResponseBytes);
          const ctype = response.headers.get("content-type") || "";
          let json: unknown = null;
          if (ctype.includes("json")) { try { json = JSON.parse(text); } catch { json = null; } }
          http = { status: response.status, headers: { "content-type": ctype }, text, json };
          emit("http_exchange", response.status >= 500 ? "ERROR" : "INFO", `${String(step["method"])} ${String(step["path"])} -> ${response.status}`, {
            status: response.status, method: String(step["method"]), path: String(step["path"]), response_preview: text.slice(0, 512),
          });
        } else if (action === "browser_open") {
          const pg = await ensureBrowser();
          const url = `${v.baseUrl}${String(step["path"])}`;
          await pg.goto(url, { waitUntil: "domcontentloaded", timeout: Math.min(15_000, Math.max(100, deadline - Date.now())) });
        } else if (action === "browser_wait") {
          await ensureBrowser();
          await page!.waitForTimeout(Math.min(clampInt(step["wait_ms"] ?? 300, 0, 3000), Math.max(0, deadline - Date.now())));
        }
        for (const a of (step["assertions"] as Assertion[] | undefined) || []) {
          assertionResults.push(await evalAssertion(a, { http, page, consoleErrors, pageErrors }));
        }
      } catch (e) {
        const err = e as Error;
        stepError = `${err.name || "Error"}: ${String(err.message || "step failed").slice(0, 500)}`;
        if (/timeout|aborted/i.test(stepError)) timedOut = true;
        emit("step_error", "ERROR", stepError, { step: String(step["id"]) });
      }
      const stepPassed = !stepError && assertionResults.every((a) => a.passed);
      results.push({
        index: i + 1, id: String(step["id"]), action, status: stepError ? (timedOut ? "timeout" : "failed") : stepPassed ? "passed" : "failed",
        duration_ms: Date.now() - s0, assertions: assertionResults, ...(stepError ? { error: stepError } : {}),
      });
      if (stepError && timedOut) break;
    }
    const ctx = { http, page, consoleErrors, pageErrors };
    const finalAssertions: AssertionResult[] = [];
    for (const a of topAssertions) finalAssertions.push(await evalAssertion(a, ctx));
    const all = [...results.flatMap((r) => r.assertions), ...finalAssertions];
    const failed = all.filter((a) => !a.passed).length;
    const status = timedOut ? "timeout" : (results.every((r) => r.status === "passed") && failed === 0) ? "passed" : "failed";
    if (status !== "passed") {
      await (page as Page | null)?.screenshot({ path: screenshotPath, fullPage: false }).catch(() => {});
    }
    return {
      protocol: PROTOCOL_V2,
      status,
      spec_id: raw.specId || String(spec["spec_id"] || ""),
      steps: results,
      assertions: finalAssertions,
      assertions_total: all.length,
      assertions_passed: all.length - failed,
      assertions_failed: failed,
      consoleErrors,
      pageErrors,
      networkEvents,
      duration_ms: Date.now() - started,
      eventsFile,
      harPath: existsSync(harPath) ? harPath : undefined,
      screenshotPath: existsSync(screenshotPath) ? screenshotPath : undefined,
      tracePath: existsSync(tracePath) ? tracePath : undefined,
    };
  } finally {
    if (context) await context.close().catch(() => {});
    redactHar(harPath);
    if (browser) await browser.close().catch(() => {});
  }
}
