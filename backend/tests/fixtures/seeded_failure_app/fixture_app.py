"""Self-contained zero-dependency seeded-failure app for Phase 2 e2e validation."""
from __future__ import annotations

import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HTML = b"""<!doctype html><html><head><title>Seeded failure</title></head><body>
<h1>Seeded failure page</h1>
<script>
function seededBrowserFailure() {
  throw new Error("seeded browser failure [REDACTED-TEST-TOKEN]");
}
window.addEventListener("load", function() {
  setTimeout(function() { seededBrowserFailure(); }, 50);
});
</script>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/api/failure"):
            print("seeded backend failure: internal detail token=supersecret123", flush=True)
            try:
                raise RuntimeError("seeded backend 500 [REDACTED-TEST-TOKEN]")
            except RuntimeError:
                traceback.print_exc()
            body = b'{"error":"seeded failure","token":"supersecret123"}'
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Secret-Token", "supersecret123")
        elif self.path.startswith("/api/health"):
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            body = HTML
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        print(f"request {self.path}", flush=True)


def main() -> None:
    port = int(os.environ.get("ATA_FIXTURE_PORT", "18090"))
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
