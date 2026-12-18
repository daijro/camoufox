r"""
isUserVerifyingPlatformAuthenticatorAvailable() is true where macOS is presented.

Stock Firefox on a Mac always answers true. The service that says so needs an
Apple entitlement this build is not signed with, so Camoucat answered false on
a Mac, and for a macOS identity anywhere (stock 159 beside it, 2026-12-13).
webauthn-uvpaa-macos.patch answers for the OS the page is presented. On Windows
the answer depends on the machine (Windows Hello), so it is not checked.

    python browser/tests/playwright/patches/webauthn-uvpaa-macos.py
"""

import http.server
import platform
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

READ = "() => PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable()"


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>x</title>")

    def log_message(self, *args):
        pass


def main() -> int:
    from camoucat.sync_api import Camoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://localhost:{server.server_address[1]}/"  # a secure context, as WebAuthn needs
    expected = {"macos": True}
    if platform.system() == "Linux":
        expected["linux"] = False
    failures = []
    for os_name, want in expected.items():
        with Camoucat(**launch_kwargs(os=os_name, headless=True, i_know_what_im_doing=True)) as browser:
            page = browser.new_page()
            page.goto(url)
            seen = page.evaluate(READ)
        print(f"  {os_name:6s} {seen}")
        if seen is not want:
            failures.append(f"{os_name}: {seen}, stock {os_name} says {want}")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: the platform authenticator is there where macOS is presented.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
