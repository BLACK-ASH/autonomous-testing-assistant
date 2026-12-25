import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { redactHar } from "../src/browser.js";
import { redactValue } from "../src/logger.js";

const cwd = process.cwd();
const browsersPath = join(cwd, "..", "data", "playwright-browsers");

function run(args: string[], env: Record<string, string> = {}) {
  return spawnSync(process.execPath, ["--import", "tsx", "src/index.ts", ...args], {
    cwd,
    input: undefined,
    encoding: "utf8",
    maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, PLAYWRIGHT_BROWSERS_PATH: browsersPath, ...env },
    timeout: 60_000,
  });
}

test("contract lists browser_test action", () => {
  const r = run(["--request-json", '{"id":"1","action":"contract"}']);
  assert.equal(r.status, 0);
  const out = JSON.parse((r.stdout || "").trim().split("\n")[0]);
  assert.equal(out.ok, true);
  assert.ok(out.result.actions.includes("browser_test"));
  assert.equal(r.stderr, "");
});

test("browser_test captures console/page errors and network events with redaction", () => {
  const dir = mkdtempSync(join(tmpdir(), "ata-browser-"));
  const html = `<!doctype html><html><body><h1>hi</h1><script>
    console.error('boom api_key=seeded_secret_xyz');
    setTimeout(() => { throw new Error('page crash password=topsecret123'); }, 10);
  </script></body></html>`;
  writeFileSync(join(dir, "index.html"), html);
  const req = JSON.stringify({
    id: "r1",
    action: "browser_test",
    payload: {
      url: "file://" + join(dir, "index.html"),
      executionId: "exe_abc",
      testId: "rec_123",
      artifactsDir: dir,
    },
  });
  const r = run(["--request-json", req], { ATA_ARTIFACTS: dir });
  assert.equal(r.status, 0, r.stderr);
  const lines = (r.stdout || "").trim().split("\n").filter(Boolean);
  assert.equal(lines.length, 1, "stdout must remain protocol JSON only");
  const resp = JSON.parse(lines[0]);
  assert.equal(resp.ok, true, JSON.stringify(resp.error));
  assert.equal(resp.result.status, "failed");

  const eventsRaw = readFileSync(join(dir, "browser-events.jsonl"), "utf8");
  const events = eventsRaw.trim().split("\n").map((l: string) => JSON.parse(l));
  assert.ok(events.some((e: any) => e.kind === "console_error" && e.severity === "ERROR"));
  assert.ok(events.some((e: any) => e.kind === "page_error" && e.severity === "ERROR"));
  assert.ok(events.some((e: any) => e.kind === "network_request"));
  assert.ok(events.every((e: any) => e.executionId === "exe_abc" && e.testId === "rec_123"));
  assert.ok(!eventsRaw.includes("seeded_secret_xyz"));
  assert.ok(!eventsRaw.includes("topsecret123"));
  assert.ok(existsSync(join(dir, "har.har")));
  assert.ok(existsSync(join(dir, "failure.png")));
  assert.ok(existsSync(join(dir, "trace.zip")));
});

test("redactValue and redactHar scrub name/value secret pairs", () => {
  const har = {
    log: {
      entries: [
        {
          request: {
            url: "http://127.0.0.1:18080/api?api_key=query_secret_xyz",
            headers: [{ name: "X-Api-Key", value: "header_secret_xyz" }],
            queryString: [{ name: "api_key", value: "param_secret_xyz" }],
          },
        },
      ],
    },
  };
  const redacted = JSON.stringify(redactValue(undefined, har));
  assert.ok(!redacted.includes("query_secret_xyz"));
  assert.ok(!redacted.includes("header_secret_xyz"));
  assert.ok(!redacted.includes("param_secret_xyz"));
  assert.ok(redacted.includes("[REDACTED]"));

  const dir = mkdtempSync(join(tmpdir(), "ata-har-"));
  const harPath = join(dir, "har.har");
  writeFileSync(harPath, JSON.stringify(har), "utf8");
  // redactHar is tested via the exported browser module.
  redactHar(harPath);
  const content = readFileSync(harPath, "utf8");
  assert.ok(!content.includes("header_secret_xyz"));
  assert.ok(!content.includes("param_secret_xyz"));
});
