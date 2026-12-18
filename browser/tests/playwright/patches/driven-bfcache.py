"""
A driven browser keeps pages in the back/forward cache, and Playwright sees them return.

Juggler could not report a page coming back from the bfcache: no navigation, no
load, no execution context. A driven browser therefore kept none, and a page
could tell: after history.back() stock Firefox fires pageshow with
persisted=true and leaves the document's scripts alone, a driven one rebuilt
the document.

The guard goes away from a page and back, by the driver and by the page, with
and without a frame of another site on it, and uses the page it finds.

    python browser/tests/playwright/patches/driven-bfcache.py
"""

import http.server
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

# The document counts its own loads and returns where a driver's world reads them.
COUNTS = """<script>document.documentElement.dataset.loads = Math.random();
addEventListener('pageshow', e => document.documentElement.dataset.persisted = e.persisted);</script>"""
PAGES = {
    "/one": "<!doctype html><title>one</title>" + COUNTS + "<button id=b>b</button><input id=i>"
            "<script>window.w = new Worker('/worker.js'); w.postMessage(1);"
            "w.onmessage = () => document.documentElement.dataset.worker = 'runs'</script>",
    "/two": "<!doctype html><title>two</title>" + COUNTS,
    "/framed": "<!doctype html><title>framed</title>" + COUNTS +
               "<iframe name=f width=300 height=200 src='http://localhost:%PORT%/inside'></iframe>",
    "/inside": "<!doctype html><title>inside</title>" + COUNTS + "<button id=b>b</button>",
    # They send each other away as soon as they return.
    "/ping": "<!doctype html><title>ping</title><script>const w = new Worker('/worker.js'); w.postMessage(1);"
             "w.onmessage = () => document.documentElement.dataset.worker = 'runs'; let returns = 0;"
             "addEventListener('pageshow', e => { if (e.persisted) {"
             "document.documentElement.dataset.returns = ++returns; if (returns < 20) history.forward() } })</script>",
    "/pong": "<!doctype html><title>pong</title>"
             "<script>addEventListener('pageshow', e => { if (e.persisted) history.back() })</script>",
    "/worker.js": "onmessage = e => postMessage(1)",
}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = PAGES.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/javascript" if self.path.endswith(".js") else "text/html")
        self.end_headers()
        try:
            self.wfile.write((body or "").replace("%PORT%", str(self.server.server_address[1])).encode())
        except BrokenPipeError:  # the page was closed while it loaded
            pass


def state(frame):
    return frame.evaluate("({...document.documentElement.dataset})")


def hears_click(frame):
    frame.evaluate("document.querySelector('#b').addEventListener('click', () => { window.heard = (window.heard || 0) + 1 })")
    before = frame.evaluate("window.heard || 0")
    frame.click("#b")
    return frame.evaluate("window.heard") > before


def checks(page, port):
    base = f"http://127.0.0.1:{port}"
    calls, logs = [], []
    page.expose_function("report", lambda value: calls.append(value))
    page.on("console", lambda message: logs.append(message.text))

    page.goto(base + "/one")
    # No browser caches a page whose worker is still loading.
    page.wait_for_selector("html[data-worker]")
    first = state(page)
    page.goto(base + "/two")
    returned = page.go_back()
    back = state(page)
    yield "go_back() finds the document as it was left", back["loads"] == first["loads"], (first, back)
    yield "the page is told it came from the cache", back["persisted"] == "true", back
    yield "the driver knows where it is", page.url == base + "/one" and page.title() == "one", page.url
    yield "go_back() answers with the document's response", bool(returned) and (
        returned.status, returned.url, "<title>one</title>" in returned.text()) == (200, base + "/one", True), returned
    yield "input reaches the page", hears_click(page), None
    page.fill("#i", "text")
    yield "and its fields", page.input_value("#i") == "text", None
    page.evaluate("report('called')")
    page.evaluate("console.log('logged')")
    page.wait_for_timeout(200)
    yield "a binding and the console are heard once", calls == ["called"] and logs == ["logged"], (calls, logs)
    yield "its worker is there", len(page.workers) == 1 and page.workers[0].evaluate("() => 2 + 3") == 5, len(page.workers)
    page.go_forward()
    yield "go_forward() too", page.title() == "two" and state(page)["persisted"] == "true", state(page)
    again = page.go_back()
    yield "and a page that returns a second time", bool(again) and "<title>one</title>" in again.text(), again
    page.go_forward()
    page.evaluate("document.body.appendChild(document.createElement('p')).textContent = 'changed'")
    page.go_back()
    page.go_forward()
    yield "what the driver did to the document stays", page.text_content("p") == "changed", None

    with page.expect_navigation():
        page.evaluate("setTimeout(() => history.back(), 0)")
    yield "the page going back by itself is a navigation", page.title() == "one" and state(page)["loads"] == first["loads"], page.url
    page.reload()
    yield "a reload makes a new document", state(page)["loads"] != first["loads"], None

    page.goto(base + "/framed", wait_until="load")
    frame = page.frame(name="f")
    inside = state(frame)
    page.goto(base + "/two")
    yield "a page's frames leave with it", len(page.frames) == 1, len(page.frames)
    page.go_back()
    page.wait_for_timeout(500)
    frame = page.frame(name="f")
    yield "and return with it", frame is not None and state(frame)["loads"] == inside["loads"], page.frames
    yield "a frame of another site is usable again", bool(frame) and hears_click(frame), None

    page.goto(base + "/ping")
    page.wait_for_selector("html[data-worker]")
    page.goto(base + "/pong")
    page.evaluate("setTimeout(() => history.back(), 0)")
    page.wait_for_timeout(4000)
    returns = page.evaluate("document.documentElement.dataset.returns")
    yield "attaching to its worker never keeps a page out of the cache", returns == "20", returns
    page.goto(base + "/one")
    yield "the page moves on", page.title() == "one", page.url


def main() -> int:
    from camoucat.sync_api import Camoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    failed = []
    try:
        with Camoucat(executable_path=str(resolve_binary()), headless=True, os="linux") as browser:
            page = browser.new_page()
            page.set_default_timeout(15_000)
            try:
                for name, passed, detail in checks(page, server.server_address[1]):
                    print(f"{'ok' if passed else 'FAIL'}  {name}" + ("" if passed else f": {detail}"), flush=True)
                    if not passed:
                        failed.append(name)
            except Exception as error:
                print(f"FAIL  stopped: {type(error).__name__}: {str(error)[:600]}")
                failed.append("stopped")
    finally:
        server.shutdown()
    if failed:
        print(f"FAIL: {len(failed)} checks: {', '.join(failed)}")
        return 1
    print("PASS: pages come back from the bfcache, and Playwright sees them return")
    return 0


if __name__ == "__main__":
    sys.exit(main())
