import test from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { handleRequest } from "../src/protocol.js";

const cwd = process.cwd();
const browsersPath = join(cwd, "..", "data", "playwright-browsers");

function run(args: string[], env: Record<string, string> = {}) {
  return spawnSync(process.execPath, ["--import", "tsx", "src/index.ts", ...args], {
    cwd,
    encoding: "utf8",
    maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, PLAYWRIGHT_BROWSERS_PATH: browsersPath, ...env },
    timeout: 60_000,
  });
}

test("contract lists monitor_browser and handleRequest marks it async", () => {
  const req = { id: "m1", action: "monitor_browser" };
  const handled = handleRequest(req);
  assert.equal(handled.ok, false);
  assert.equal(handled.error?.code, "ASYNC_ACTION");
  const r = run(["--request-json", '{"id":"1","action":"contract"}']);
  assert.equal(r.status, 0);
  const out = JSON.parse((r.stdout || "").trim().split("\n")[0]);
  assert.ok(out.result.actions.includes("monitor_browser"));
});

test("monitor_browser rejects non-loopback urls and artifacts outside allowed root", () => {
  const dir = mkdtempSync(join(tmpdir(), "ata-mon-bad-"));
  const badUrl = run(
    [
      "--request-json",
      JSON.stringify({
        id: "m2",
        action: "monitor_browser",
        payload: { url: "http://example.com/", executionId: "mon_x", testId: "t1", artifactsDir: dir },
      }),
    ],
    { ATA_ARTIFACTS: dir },
  );
  const out1 = JSON.parse((badUrl.stdout || "").trim());
  assert.equal(out1.ok, false);
  assert.equal(out1.error.code, "MONITOR_ERROR");

  const badDir = run(
    [
      "--request-json",
      JSON.stringify({
        id: "m3",
        action: "monitor_browser",
        payload: { url: "http://127.0.0.1:1/", executionId: "mon_x", testId: "t1", artifactsDir: "/tmp/not-allowed" },
      }),
    ],
    { ATA_ARTIFACTS: dir },
  );
  const out2 = JSON.parse((badDir.stdout || "").trim());
  assert.equal(out2.ok, false);
  assert.equal(out2.error.code, "MONITOR_ERROR");
});

test("monitor_browser streams console/page/http events with redaction and loopback guard", async () => {
  const dir = mkdtempSync(join(tmpdir(), "ata-mon-"));
  const serverScript = `
const http = require("node:http");
const html = \`<!doctype html><html><body><h1>mon</h1><script>
  fetch('/api/ping?token=query_secret_999');
  fetch('http://example.com/external-should-be-blocked');
  console.error('mon console secret password=abc12345');
  setTimeout(() => { throw new Error('mon page boom'); }, 40);
</script></body></html>\`;
const srv = http.createServer((req, res) => {
  if (req.url.startsWith('/api/')) {
    res.writeHead(200, {'content-type': 'application/json'});
    res.end(JSON.stringify({ok: true}));
    return;
  }
  res.writeHead(200, {'content-type': 'text/html'});
  res.end(html);
});
srv.listen(0, '127.0.0.1', () => process.stdout.write(String(srv.address().port) + '\\n'));
`;
  const srv = spawn(process.execPath, ["-e", serverScript], { stdio: ["ignore", "pipe", "pipe"] });
  try {
    const port = await new Promise<string>((resolve, reject) => {
      let buf = "";
      const timer = setTimeout(() => reject(new Error("server port timeout")), 5000);
      srv.stdout.on("data", (chunk: unknown) => {
        buf += String(chunk);
        const line = buf.split("\n")[0].trim();
        if (line) {
          clearTimeout(timer);
          resolve(line);
        }
      });
      srv.on("exit", (code: number) => reject(new Error(`server exited early ${code}`)));
    });

    const req = JSON.stringify({
      id: "m4",
      action: "monitor_browser",
      payload: {
        url: `http://127.0.0.1:${port}/`,
        executionId: "mon_test",
        testId: "monitor",
        artifactsDir: join(dir, "browser"),
        correlationId: "corr_test_1",
        durationMs: 1500,
      },
    });
    const r = run(["--request-json", req], { ATA_ARTIFACTS: dir });
    assert.equal(r.status, 0, r.stderr);
    const lines = (r.stdout || "").trim().split("\n").filter(Boolean);
    assert.equal(lines.length, 1, "stdout must remain protocol JSON only");
    const resp = JSON.parse(lines[0]);
    assert.equal(resp.ok, true, JSON.stringify(resp.error));

    const eventsFile = join(dir, "browser", "monitor-events.jsonl");
    assert.ok(existsSync(eventsFile));
    const raw = readFileSync(eventsFile, "utf8");
    const events = raw.trim().split("\n").map((l: string) => JSON.parse(l));
    assert.ok(events.some((e: any) => e.kind === "console_error" && e.severity === "ERROR"));
    assert.ok(events.some((e: any) => e.kind === "page_error" && e.severity === "ERROR"));
    assert.ok(
      events.some(
        (e: any) =>
          e.kind === "http_exchange" &&
          e.payload.method === "GET" &&
          e.payload.path === "/api/ping" &&
          e.payload.status_code === 200 &&
          typeof e.payload.duration_ms === "number" &&
          e.payload.initiator === "browser",
      ),
    );
    assert.ok(events.every((e: any) => e.correlationId === "corr_test_1" && e.executionId === "mon_test"));
    assert.ok(!raw.includes("abc12345"));
    assert.ok(!raw.includes("query_secret_999"));
    assert.ok(
      !events.some((e: any) => e.kind === "http_exchange" && JSON.stringify(e).includes("example.com")),
      "non-loopback request must be blocked from reaching network",
    );
    assert.ok(!existsSync(join(dir, "browser", "har.har")), "monitor mode must not write HAR files");
  } finally {
    srv.kill("SIGKILL");
  }
});
