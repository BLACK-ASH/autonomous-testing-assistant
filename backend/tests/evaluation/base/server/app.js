const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const { mountUserRoutes } = require("./routes/users.js");
const { mountProjectRoutes } = require("./routes/projects.js");

function createApp() {
  const routes = [];
  const app = {
    get(routePath, handler) {
      routes.push({ method: "GET", path: routePath, handler });
    },
    post(routePath, handler) {
      routes.push({ method: "POST", path: routePath, handler });
    },
    put(routePath, handler) {
      routes.push({ method: "PUT", path: routePath, handler });
    },
    delete(routePath, handler) {
      routes.push({ method: "DELETE", path: routePath, handler });
    },
  };
  app.get("/api/health", function healthHandler(req, res) {
    res.json(200, { status: "ok" });
  });
  mountUserRoutes(app);
  mountProjectRoutes(app);
  return { routes, app };
}

function send(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Content-Length": Buffer.byteLength(text),
  });
  res.end(text);
}

function matchRoute(route, pathname) {
  const expected = route.path.split("/").filter(Boolean);
  const actual = pathname.split("/").filter(Boolean);
  if (expected.length !== actual.length) return null;
  const params = {};
  for (let i = 0; i < expected.length; i += 1) {
    if (expected[i].startsWith(":")) {
      params[expected[i].slice(1)] = decodeURIComponent(actual[i]);
    } else if (expected[i] !== actual[i]) {
      return null;
    }
  }
  return params;
}

function dispatch(routes, req, res) {
  const url = new URL(req.url, "http://127.0.0.1");
  let body = "";
  req.on("data", (chunk) => {
    body += chunk;
    if (body.length > 65536) {
      send(res, 413, { error: "payload too large" });
      req.destroy();
    }
  });
  req.on("end", () => {
    let parsed = null;
    if (body) {
      try {
        parsed = JSON.parse(body);
      } catch (err) {
        return send(res, 400, { error: "invalid json" });
      }
    }
    for (const route of routes) {
      if (route.method !== req.method) continue;
      const params = matchRoute(route, url.pathname);
      if (params === null) continue;
      req.params = params;
      req.body = parsed;
      return route.handler(req, { json: (status, data) => send(res, status, data) });
    }
    return send(res, 404, { error: "not found" });
  });
}

function serveStatic(req, res) {
  const root = path.resolve(__dirname, "..", "public");
  const rel = req.url === "/" ? "index.html" : req.url.replace(/^\/+/, "").split("?")[0];
  const target = path.resolve(root, rel);
  if (target !== path.join(root, "index.html") && !target.startsWith(root + path.sep)) {
    return send(res, 403, { error: "forbidden" });
  }
  fs.readFile(target, (err, data) => {
    if (err) return send(res, 404, { error: "not found" });
    const ext = path.extname(target);
    const ctype =
      ext === ".html"
        ? "text/html; charset=utf-8"
        : ext === ".js"
        ? "application/javascript; charset=utf-8"
        : "text/plain; charset=utf-8";
    res.writeHead(200, { "Content-Type": ctype, "Content-Length": data.length });
    res.end(data);
  });
}

function start(port) {
  const { routes } = createApp();
  const server = http.createServer((req, res) => {
    if (req.url.startsWith("/api/")) return dispatch(routes, req, res);
    return serveStatic(req, res);
  });
  server.listen(port, "127.0.0.1");
  return server;
}

if (require.main === module) {
  start(Number(process.env.ATA_FIXTURE_PORT || 18080));
}

module.exports = { createApp, dispatch, matchRoute, send, serveStatic, start };
