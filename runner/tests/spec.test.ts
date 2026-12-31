import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { runSpec, validateSpecPayload } from "../src/spec.js";

const cwd = process.cwd();
const browsersPath = join(cwd, "..", "data", "playwright-browsers");

function runCli(payload: unknown, artifactsDir: string) {
  return spawnSync(process.execPath, ["--import", "tsx", "src/index.ts", "--request-json", JSON.stringify({
    id: "s1", action: "execute_spec", payload,
  })], {
    cwd,
    encoding: "utf8",
    maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, ATA_ARTIFACTS: artifactsDir, PLAYWRIGHT_BROWSERS_PATH: browsersPath },
    timeout: 60_000,
  });
}

test("execute_spec runs structured HTTP steps and reports assertion failures", async () => {
  const server = createServer((req, res) => {
    if (req.url === "/api/items") {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify([{ id: "p1", title: "Alpha" }]));
    } else {
      res.writeHead(404, { "content-type": "application/json" });
      res.end(JSON.stringify({ error: "missing" }));
    }
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = (server.address() as { port: number }).port;
  const artifactsDir = mkdtempSync(join(tmpdir(), "ata-spec-"));
  const prevArtifacts = process.env["ATA_ARTIFACTS"];
  process.env["ATA_ARTIFACTS"] = artifactsDir;
  const base = { protocol: "ata-runner/v0.2", baseUrl: `http://127.0.0.1:${port}`, executionId: "exe_1", testId: "gt_1", artifactsDir };
  const spec = {
    schema_version: "1.0.0", spec_id: "gt_1", kind: "api_step_test",
    steps: [
      { id: "s1", action: "http_request", method: "GET", path: "/api/items", assertions: [
        { type: "status_code", op: "eq", expected: 200 },
        { type: "json_path", op: "eq", path: "0.id", expected: "p1" },
      ] },
    ],
    assertions: [],
  };
  try {
    const ok = await runSpec({ ...base, specId: "gt_1", spec });
    assert.equal(ok["status"], "passed");
    assert.equal(ok["assertions_failed"], 0);
    assert.equal(ok["protocol"], "ata-runner/v0.2");

    const bad = JSON.parse(JSON.stringify(spec));
    bad.steps[0].assertions[0].expected = 201;
    const failed = await runSpec({ ...base, specId: "gt_1", spec: bad });
    assert.equal(failed["status"], "failed");
    assert.equal(failed["assertions_failed"], 1);
    assert.equal((failed["steps"] as { status: string }[])[0].status, "failed");
    assert.ok(readFileSync(join(artifactsDir, "browser-events.jsonl"), "utf8").includes("http_exchange"));
  } finally {
    server.close();
    if (prevArtifacts === undefined) delete process.env["ATA_ARTIFACTS"];
    else process.env["ATA_ARTIFACTS"] = prevArtifacts;
  }
});

test("cli dispatches execute_spec with structured error codes", () => {
  const dir = mkdtempSync(join(tmpdir(), "ata-spec-cli-"));
  const r = runCli({ protocol: "ata-runner/v0", baseUrl: "http://127.0.0.1:19199", executionId: "exe_1", testId: "gt_1", artifactsDir: dir, spec: {} }, dir);
  assert.equal(r.status, 0, r.stderr);
  const out = JSON.parse(r.stdout.trim().split("\n")[0]);
  assert.equal(out.ok, false);
  assert.equal(out.error.code, "SPEC_ERROR");
});

test("validateSpecPayload blocks unsafe baseUrl, artifactsDir and closed-vocabulary violations", () => {
  const dir = mkdtempSync(join(tmpdir(), "ata-spec-block-"));
  process.env["ATA_ARTIFACTS"] = dir;
  const base = { protocol: "ata-runner/v0.2", baseUrl: "http://127.0.0.1:19199", executionId: "exe_1", testId: "gt_1", artifactsDir: dir };
  const spec = { schema_version: "1.0.0", kind: "api_step_test", steps: [
    { id: "s1", action: "http_request", method: "GET", path: "/api/health", assertions: [{ type: "status_code", op: "eq", expected: 200 }] },
  ], assertions: [] };
  assert.equal(validateSpecPayload({ ...base, spec }).port, 19199);
  for (const override of [
    { baseUrl: "http://example.com:19199" },
    { baseUrl: "http://127.0.0.1:99999" },
    { baseUrl: "https://127.0.0.1:19199" },
    { artifactsDir: "/tmp" },
    { spec: { ...spec, steps: [{ id: "s1", action: "shell", path: "/x" }] } },
    { spec: { ...spec, steps: [{ id: "s1", action: "http_request", method: "GET", path: "/x", headers: { "x-evil": "1" } }] } },
    { spec: { ...spec, steps: [{ id: "s1", action: "http_request", method: "GET", path: "/x", assertions: [{ type: "eval", op: "eq", expected: true }] }] } },
  ]) {
    assert.throws(() => validateSpecPayload({ ...base, spec, ...override }));
  }
});
