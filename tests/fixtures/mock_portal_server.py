from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread


PORTAL_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>QA Orders Portal</title>
  <style>
    body { font-family: sans-serif; margin: 2rem; }
    label { display: block; margin-top: 1rem; }
    button, select { margin-top: .5rem; padding: .5rem; }
    [hidden] { display: none !important; }
    .order { padding: .4rem; border-bottom: 1px solid #ddd; }
  </style>
</head>
<body>
  <main id="app">
    <h1>Sign in</h1>
    <form id="login-form">
      <label for="username">Username</label>
      <input id="username" name="username" autocomplete="username">
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="current-password">
      <button id="login-submit" data-testid="login-submit" type="submit">Sign in</button>
      <p id="login-error" role="alert" hidden>Invalid username or password</p>
    </form>
  </main>
  <script>
    (function () {
      const app = document.getElementById("app");
      const form = document.getElementById("login-form");
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        const username = document.getElementById("username").value;
        const password = document.getElementById("password").value;
        if (username !== "qa_user" || password !== "qa_local_secret") {
          document.getElementById("login-error").hidden = false;
          return;
        }
        renderOrders();
      });

      function renderOrders() {
        app.innerHTML = `
          <h1>Orders dashboard</h1>
          <label for="status-filter">Status</label>
          <select id="status-filter" name="status">
            <option value="all">All</option>
            <option value="pending">Pending</option>
            <option value="completed">Completed</option>
          </select>
          <section id="orders" aria-label="Orders">
            <div class="order" data-status="pending">
              <button data-testid="pending-order-1001" type="button">Pending order #1001</button>
            </div>
            <div class="order" data-status="pending">
              <button data-testid="pending-order-1002" type="button">Pending order #1002</button>
            </div>
            <div class="order" data-status="completed">
              <button data-testid="completed-order-2001" type="button">Completed order #2001</button>
            </div>
          </section>`;
        document.getElementById("status-filter").addEventListener("change", function (event) {
          const selected = event.target.value;
          document.querySelectorAll(".order").forEach(function (row) {
            row.hidden = selected !== "all" && row.dataset.status !== selected;
          });
        });
        history.replaceState(null, "", "/orders");
      }
    })();
  </script>
</body>
</html>"""


class MockPortalHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = PORTAL_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class MockPortalServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._server = ThreadingHTTPServer((host, port), MockPortalHandler)
        self._thread = Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}/"

    def start(self) -> "MockPortalServer":
        self._thread.start()
        return self

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> "MockPortalServer":
        return self.start()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


if __name__ == "__main__":
    with MockPortalServer() as server:
        print(server.url)
        try:
            server._server.serve_forever()
        except KeyboardInterrupt:
            pass
