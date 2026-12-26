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

function request(base, method, pathName, body) {
  return fetch(base + pathName, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(3000),
  });
}

test("GET /api/health returns ok", async () => {
  await withServer(async (base) => {
    const res = await request(base, "GET", "/api/health");
    assert.equal(res.status, 200);
    assert.equal((await res.json()).status, "ok");
  });
});

test("GET /api/users returns user list", async () => {
  await withServer(async (base) => {
    const res = await request(base, "GET", "/api/users");
    assert.equal(res.status, 200);
    assert.ok((await res.json()).users.length >= 2);
  });
});

test("GET /api/users/:id returns matching user", async () => {
  await withServer(async (base) => {
    const res = await request(base, "GET", "/api/users/1");
    assert.equal(res.status, 200);
    assert.equal((await res.json()).user.name, "Ada");
  });
});

test("GET /api/users/:id returns 404 for unknown id", async () => {
  await withServer(async (base) => {
    const res = await request(base, "GET", "/api/users/999");
    assert.equal(res.status, 404);
  });
});

test("POST /api/users rejects missing required fields", async () => {
  await withServer(async (base) => {
    const res = await request(base, "POST", "/api/users", { name: "NoEmail" });
    assert.equal(res.status, 400);
  });
});

test("PUT /api/users/:id updates an existing user", async () => {
  await withServer(async (base) => {
    const res = await request(base, "PUT", "/api/users/1", { name: "Ada Lovelace" });
    assert.equal(res.status, 200);
    assert.equal((await res.json()).user.name, "Ada Lovelace");
  });
});

test("DELETE /api/users/:id deletes an existing user", async () => {
  await withServer(async (base) => {
    const res = await request(base, "DELETE", "/api/users/2");
    assert.equal(res.status, 200);
  });
});

test("POST /api/users rejects malformed JSON with 400", async () => {
  await withServer(async (base) => {
    const res = await fetch(base + "/api/users", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{invalid-json",
      signal: AbortSignal.timeout(3000),
    });
    assert.equal(res.status, 400);
  });
});
