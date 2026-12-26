const test = require("node:test");
const assert = require("node:assert/strict");
const { once } = require("node:events");
const { start } = require("../server/app.js");

async function withServer(fn) {
  const server = start(0);
  await once(server, "listening");
  try {
    await fn(`http://127.0.0.1:${server.address().port}`);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
}

function request(base, method, pathName, body, headers = {}) {
  return fetch(base + pathName, {
    method,
    headers: body ? { "Content-Type": "application/json", ...headers } : headers,
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(3000),
  });
}

test("GET /api/projects returns project list", async () => {
  await withServer(async (base) => {
    const res = await request(base, "GET", "/api/projects");
    assert.equal(res.status, 200);
    assert.ok((await res.json()).projects.length >= 2);
  });
});

test("GET /api/projects/:id returns matching project", async () => {
  await withServer(async (base) => {
    const res = await request(base, "GET", "/api/projects/p1");
    assert.equal(res.status, 200);
    assert.equal((await res.json()).project.title, "Alpha");
  });
});

test("GET /api/projects?status=archived filters by status", async () => {
  await withServer(async (base) => {
    const res = await request(base, "GET", "/api/projects?status=archived");
    assert.equal(res.status, 200);
    assert.deepEqual(
      (await res.json()).projects.map((p) => p.id),
      ["p2"],
    );
  });
});

test("POST /api/projects rejects missing title", async () => {
  await withServer(async (base) => {
    const res = await request(base, "POST", "/api/projects", { status: "active" });
    assert.equal(res.status, 400);
  });
});

test("DELETE /api/projects/:id requires token", async () => {
  await withServer(async (base) => {
    const res = await request(base, "DELETE", "/api/projects/p1");
    assert.equal(res.status, 403);
  });
});

test("DELETE /api/projects/:id succeeds with token", async () => {
  await withServer(async (base) => {
    const res = await request(base, "DELETE", "/api/projects/p2", null, {
      "x-api-token": "synthetic-local-check",
    });
    assert.equal(res.status, 200);
  });
});
