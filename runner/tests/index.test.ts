import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";

const cwd = process.cwd();

function run(args: string[], input?: string) {
  return spawnSync(process.execPath, ["--import", "tsx", "src/index.ts", ...args], {
    cwd,
    input,
    encoding: "utf8",
    maxBuffer: 2 * 1024 * 1024,
  });
}

function firstJson(stdout: string) {
  const line = (stdout || "").trim().split("\n").find(Boolean) || "";
  return JSON.parse(line);
}

test("cli handles --request-json", () => {
  const r = run(["--request-json", '{"id":"1","action":"ping"}']);
  assert.equal(r.status, 0);
  const out = firstJson(r.stdout || "");
  assert.equal(out.ok, true);
  assert.equal(out.result.pong, true);
});

test("cli rejects malformed json safely", () => {
  const r = run(["--request-json", "{nope"]);
  assert.equal(r.status, 2);
  const out = firstJson(r.stdout || "");
  assert.equal(out.ok, false);
  assert.equal(out.error.code, "INVALID_JSON");
  assert.equal(out.error.message, "invalid JSON");
});

test("cli rejects oversized request-json", () => {
  const huge = "a".repeat(300_000);
  const r = run(["--request-json", `{"id":"1","action":"ping","payload":{"x":"${huge}"}}`]);
  // OS may reject giant argv (E2BIG); runner must still reject oversized input via stdio path.
  if (r.error && (r.error as any).code === "E2BIG") {
    const r2 = run([], `{"id":"1","action":"ping","payload":{"x":"${huge}"}}\n`);
    const out = firstJson(r2.stdout || "");
    assert.equal(out.error.code, "PAYLOAD_TOO_LARGE");
    return;
  }
  const out = firstJson(r.stdout || "");
  assert.equal(out.error.code, "PAYLOAD_TOO_LARGE");
});

test("stdio mode ignores blank lines and handles invalid json", () => {
  const r = run([], '\n{"id":"1","action":"ping"}\n{bad}\n');
  const lines = (r.stdout || "").trim().split("\n").filter(Boolean).map((l: string) => JSON.parse(l));
  assert.equal(lines[0].ok, true);
  assert.equal(lines[1].ok, false);
  assert.equal(lines[1].error.code, "INVALID_JSON");
});

test("stdio mode rejects oversized line", () => {
  const huge = "a".repeat(300_000);
  const r = run([], `{"id":"1","action":"ping","payload":{"x":"${huge}"}}\n`);
  const lines = (r.stdout || "").trim().split("\n").filter(Boolean).map((l: string) => JSON.parse(l));
  assert.ok(lines.some((x: any) => x?.error?.code === "PAYLOAD_TOO_LARGE"));
});

test("stdout is protocol JSON only", () => {
  const r = run(["--request-json", '{"id":"1","action":"contract"}']);
  const lines = (r.stdout || "").trim().split("\n").filter(Boolean);
  assert.equal(lines.length, 1);
  const out = JSON.parse(lines[0]);
  assert.equal(out.ok, true);
  assert.equal(r.stderr, "");
});
