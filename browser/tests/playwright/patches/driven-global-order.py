"""
A page's globals are in the same order whether or not Playwright drives the browser.

A window's WebIDL interfaces are defined on it lazily, the first time anything
needs one, and Object.getOwnPropertyNames(window) lists them in the order they
were defined. Code outside the page that wraps a DOM object for itself still
defines that object's interface on the page's window. Juggler did that before
the page's first script ran: it read `location` (FrameTree), defining
`Location`, and its window actor took DOMWindowCreated and
DOMDocElementInserted as JS events, defining `Event`. A page whose first line
lists its globals saw both early, under Playwright only, on every page.

The same holds later in a document's life: Juggler took DOMContentLoaded and
load as JS events, so a frame that had not yet used an event found `Event`
defined once they had fired. A worker's globals must not move either.

No add-ons: uBlock Origin's page scripts use some interfaces too, and a browser
nobody drives opens the page before the add-on has started.

The guard serves a page whose first script sends that list, with a same-origin
frame that sends its own after load without touching an event, and a dedicated
worker that sends its own. It loads the page in the binary under test with no
driver, then through Playwright with the same launch options, and fails when
any of the lists differ.

    python browser/tests/playwright/patches/driven-global-order.py
"""

import difflib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

PAGE_TIMEOUT_S = 60
SEND = "fetch('/names?%s', {method: 'POST', body: JSON.stringify(Object.getOwnPropertyNames(globalThis))});"
PAGES = {
    "/": "<!doctype html><html><head><script>" + SEND % "page" + "</script></head><body>"
         "<script>setTimeout(() => document.body.append(Object.assign(document.createElement('iframe'),"
         "{src: '/frame'})), 2000); new Worker('/worker.js')</script></body></html>",
    # The frame joins a page that has painted: reader mode's check reads the window's
    # first MozAfterPaint, and when that is the frame's, stock Firefox too creates
    # Event and DOMRectList in the frame early (4 of 14 undriven runs).
    # The timers' callbacks take no event; load has fired long before the second.
    "/frame": "<!doctype html><script>setTimeout(() => { " + SEND % "frame" + " }, 1500);</script>",
    "/worker.js": "function named() {}\n" + SEND % "worker",
}
WHERE = ("page", "frame", "worker")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = PAGES.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/javascript" if self.path.endswith(".js") else "text/html")
        self.end_headers()
        self.wfile.write((body or "").encode())

    def do_POST(self):
        names = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(204)
        self.end_headers()
        self.server.names[self.path.partition("?")[2]] = names
        if set(WHERE) <= set(self.server.names):
            self.server.arrived.set()


def undriven(binary, options, url):
    """The binary with the launcher's prefs, environment and arguments, and no Juggler pipe."""
    profile = tempfile.mkdtemp(prefix="driven-global-order-")
    Path(profile, "user.js").write_text("".join(
        f"user_pref({json.dumps(k)}, {json.dumps(v)});\n" for k, v in options["firefox_user_prefs"].items()))
    env = {**os.environ, **{k: str(v) for k, v in options["env"].items()}}
    args = [a for a in options["args"] if a not in ("-headless", "--headless")]
    proc = subprocess.Popen([str(binary), *args, "--headless", "--no-remote", "--profile", profile, url],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return profile, proc


def main() -> int:
    from camoucat import launch_options, DefaultAddons
    from camoucat.sync_api import Camoucat

    binary = resolve_binary()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    lists = {}
    try:
        server.arrived, server.names = threading.Event(), {}
        profile, proc = undriven(binary, launch_options(executable_path=str(binary), headless=True, os="linux", exclude_addons=list(DefaultAddons)), url)
        try:
            if server.arrived.wait(PAGE_TIMEOUT_S):
                lists["undriven"] = server.names
        finally:
            subprocess.run(["pkill", "-9", "-f", profile], capture_output=True)
            proc.wait()
        server.arrived, server.names = threading.Event(), {}
        with Camoucat(executable_path=str(binary), headless=True, os="linux", exclude_addons=list(DefaultAddons)) as browser:
            browser.new_page().goto(url)
            if server.arrived.wait(PAGE_TIMEOUT_S):
                lists["driven"] = server.names
    finally:
        server.shutdown()

    for name in ("undriven", "driven"):
        if name not in lists:
            print(f"FAIL: the {name} page never reported its globals")
            return 1
    failed = []
    for where in WHERE:
        a, b = lists["undriven"][where], lists["driven"][where]
        print(f"{where}: {len(a)} globals undriven, {len(b)} driven")
        if a == b:
            continue
        failed.append(where)
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
            if op != "equal":
                print(f"  {op}: undriven {a[i1:i2]} -> driven {b[j1:j2]}")
    if failed:
        print(f"FAIL: Playwright changes the order of the globals in: {', '.join(failed)}")
        return 1
    print("PASS: a page's, a frame's and a worker's globals are defined in the same order under Playwright")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
