import test from "node:test";
import assert from "node:assert/strict";
import { handleRequest, MAX_PAYLOAD_BYTES, validateRequest } from "../src/protocol.js";

test("ping returns pong", () => {
  const res = handleRequest({ id: "1", action: "ping" });
  assert.equal(res.ok, true);
  assert.equal(res.result?.["pong"], true);
});

test("unknown action errors", () => {
  const res = handleRequest({ id: "2", action: "nope" });
  assert.equal(res.ok, false);
  assert.equal(res.error?.code, "UNKNOWN_ACTION");
});

test("rejects malformed shapes", () => {
  for (const bad of [null, [], "x", { action: "ping" }, { id: 1, action: "ping" }, { id: "1", action: "PING!" }, { id: "1", action: "ping", payload: [] }]) {
    const res = handleRequest(bad);
    assert.equal(res.ok, false);
    assert.equal(res.error?.code === "BAD_REQUEST" || res.error?.code === "UNKNOWN_ACTION", true);
  }
});

test("rejects oversized payload", () => {
  const big = "a".repeat(MAX_PAYLOAD_BYTES + 10);
  const v = validateRequest({ id: "1", action: "ping", payload: { big } });
  assert.equal(v.ok, false);
  if (!v.ok) assert.equal(v.error.code, "PAYLOAD_TOO_LARGE");
});
