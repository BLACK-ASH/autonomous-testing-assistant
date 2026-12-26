const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "..", "public", "client-app.js"), "utf8");

async function loadClient() {
  const nodes = { users: { textContent: "" }, projects: { textContent: "" } };
  const listeners = {};
  const context = {
    document: { getElementById: (id) => nodes[id] || null },
    window: { addEventListener: (name, fn) => { listeners[name] = fn; } },
    fetch: (url) =>
      Promise.resolve({
        json: () =>
          Promise.resolve(
            url === "/api/users"
              ? { users: [{ name: "Ada" }] }
              : { projects: [{ title: "Alpha" }] },
          ),
      }),
    console,
  };
  vm.createContext(context);
  vm.runInContext(source, context, { filename: "public/client-app.js" });
  assert.equal(typeof listeners.load, "function", "load listener registered");
  await listeners.load();
  return nodes;
}

test("client boot renders users and projects", async () => {
  const nodes = await loadClient();
  assert.equal(nodes.users.textContent, "Ada");
  assert.equal(nodes.projects.textContent, "Alpha");
});
