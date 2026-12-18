"""
goto() returns for a 4xx or 5xx response that turns out to be empty.

Firefox shows its own page for one (about:neterror, e=httpErrorPage or serverError). When the
response did not say it would be empty, Firefox opens that page after the
response's own, and it never fires load, in stock Firefox either: goto() waited
for its whole timeout.

    python browser/tests/playwright/patches/driven-empty-error.py
"""

import http.server
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(int(self.path[1:]) if self.path[1:].isdigit() else 404)
        self.end_headers()  # no Content-Length: the empty body is found at its end


def main() -> int:
    from camoucat.sync_api import Camoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_address[1]}"
    failures = []
    with Camoucat(headless=True, executable_path=str(resolve_binary()), i_know_what_im_doing=True) as browser:
        for status in (404, 200, 403, 503):
            page = browser.new_page()
            try:
                got = page.goto(f"{site}/{status}", timeout=10_000).status
            except Exception as error:
                got = str(error).splitlines()[0]
            print(f"  an empty {status}: {got}")
            if got != status:
                failures.append(f"an empty {status}: {got}")
    for failure in failures:
        print(f"FAIL: {failure}")
    if not failures:
        print("PASS: goto() returns for an empty error response")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
