"""Reference app for the v1 application contract: one HTTP port from $PORT, a health endpoint."""
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

RELEASE = os.environ.get("RELEASE", "dev")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok" if self.path == "/health" else f"hello from release {RELEASE}\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # stdout only, one line per request
        print(f"{self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"listening on {port} release={RELEASE}", flush=True)
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
