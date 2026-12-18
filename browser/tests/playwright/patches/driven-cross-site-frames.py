"""
A driven browser isolates sites, and Playwright still follows every frame.

Juggler used to hear a page's frames from one content process, so it turned
Firefox's site isolation off for a driven browser. A page can tell: a frame of
another site then shares the page's process, with its message ordering, its
speech voices, its canvas and the screen position it reads.

The guard opens a page with a frame of another site (127.0.0.1 and localhost),
which itself holds a frame of the first site, checks that the frames are in
processes of their own, and uses them the way a driver does: evaluating,
locating, clicking, typing, uploading, dragging, touching, moving them between
processes and taking them away.

    python browser/tests/playwright/patches/driven-cross-site-frames.py
"""

import http.server
import itertools
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

TOP = """<!doctype html><title>top</title><style>body{margin:0}</style>
<div style="height:120px">top</div><input id="own">
<iframe id="outer" name="outer" style="display:block;margin-left:40px;border:7px solid;padding:5px;width:500px;height:400px"
 src="http://localhost:%PORT%/middle"></iframe><div style="height:3000px"></div>"""
MIDDLE = """<!doctype html><title>middle</title><style>body{margin:0}</style>
<button id="b" style="margin:30px;width:100px;height:40px" onclick="window.clicks=(window.clicks||0)+1;
 window.at=[event.clientX,event.clientY];window.trusted=event.isTrusted">press</button>
<input id="i"><input id="f" type="file"><select id="s"><option>one<option>two</select>
<div id="from" draggable="true" style="width:60px;height:30px;background:red"
 ondragstart="event.dataTransfer.setData('text','x')">from</div>
<div id="to" style="width:60px;height:30px;background:blue" ondragover="event.preventDefault()"
 ondrop="event.preventDefault();window.dropped=event.dataTransfer.getData('text')">to</div>
<iframe id="inner" name="inner" width=200 height=100 src="http://127.0.0.1:%PORT%/inner"></iframe>
<div style="height:1500px"></div><button id="low" onclick="window.low=true">low</button>
<script>onkeydown = e => { window.lastKey = e.key };
 window.worker = new Worker('/worker.js');</script>"""
INNER = """<!doctype html><title>inner</title><body style="margin:0"><button id="b"
 onclick="window.clicked=true">in</button></body>"""
PAGES = {"/": TOP, "/middle": MIDDLE, "/inner": INNER, "/next": "<!doctype html><title>next</title>next",
         "/worker.js": "onmessage = e => postMessage(e.data * 2)"}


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


def near(at, x, y):
    """A pointer is aimed as a person's is, to a few pixels."""
    return abs(at[0] - x) <= 4 and abs(at[1] - y) <= 4


def checks(page, port):
    """(name, passed, detail) for each way a driver uses the frames."""
    top = f"http://127.0.0.1:{port}/"
    other = f"http://localhost:{port}/"
    calls, logs, dialogs = [], [], []
    page.context.expose_binding("report", lambda source, value: calls.append((source["frame"].name, value)))
    page.context.add_init_script("window.fromInit = 'init'")
    page.on("console", lambda message: logs.append(message.text))
    page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.accept()))
    page.goto(top, wait_until="load")

    outer, inner = page.frame(name="outer"), page.frame(name="inner")
    yield "both frames are reported, by name and URL", bool(
        outer and inner and outer.url == other + "middle" and inner.url == top + "inner"), [f.url for f in page.frames]
    yield "the frames nest", inner.parent_frame == outer and outer.parent_frame == page.main_frame, None
    # Isolation as the page sees it: a window of another process has no position to read.
    titles = [page.title(), outer.title(), inner.title()]
    yield "each frame evaluates in its own document", titles == ["top", "middle", "inner"], titles
    inits = [f.evaluate("window.fromInit") for f in (page.main_frame, outer, inner)]
    yield "init scripts run in every frame", inits == ["init"] * 3, inits
    for frame in (outer, inner):
        frame.evaluate("report(document.title)")
    yield "bindings call back from every frame", calls == [("outer", "middle"), ("inner", "inner")], calls
    outer.evaluate("console.log('from middle')")
    page.wait_for_timeout(200)
    yield "the console is heard from every frame", "from middle" in logs, logs

    element = page.query_selector("#outer")
    yield "an element gives its content frame", element.content_frame() == outer, None
    yield "a frame gives its element", outer.frame_element().get_attribute("id") == "outer", None
    button = outer.query_selector("#b")
    yield "an element gives its owner frame", button.owner_frame() == outer, None
    box = button.bounding_box()
    # The border is a whole number of device pixels, at the display scale drawn.
    expected = page.evaluate("""() => { const e = document.querySelector('#outer'), r = e.getBoundingClientRect();
        return [r.x + e.clientLeft + 5 + 30, r.y + e.clientTop + 5 + 30, 100, 40] }""")
    yield "a box in a frame is in the page's coordinates", all(
        abs(box[k] - v) < 1 for k, v in zip(("x", "y", "width", "height"), expected)), (box, expected)
    outer.evaluate("document.querySelector('#b').addEventListener('click', e => { window.heard = [e.clientX, e.clientY, e.isTrusted] })")
    outer.click("#b", position={"x": 10, "y": 12})
    click = outer.evaluate("window.heard")
    yield "a click lands where it was aimed", near(click, 42, 44) and click[2] is True, click
    page.evaluate("document.querySelector('#outer').style.transform = 'perspective(500px) rotateY(50deg)'")
    outer.click("#b")
    click = outer.evaluate("window.heard")
    page.evaluate("document.querySelector('#outer').style.transform = ''")
    yield "and in a frame turned away in perspective", abs(click[0] - 80) <= 8 and abs(click[1] - 50) <= 8, click
    inner.evaluate("document.querySelector('#b').addEventListener('click', () => { window.heard = true })")
    inner.click("#b")
    yield "and in a frame in a frame", inner.evaluate("window.heard") is True, None
    outer.evaluate("document.querySelector('#low').addEventListener('click', () => { window.low = true })")
    outer.click("#low")
    yield "a click scrolls the frame to its target", outer.evaluate("window.low") is True, None

    outer.fill("#i", "filled")
    outer.press("#i", "End")
    page.keyboard.type("Ab")
    value = outer.input_value("#i")
    yield "a frame's field fills and takes keys", value == "filledAb", value
    page.fill("#own", "x")
    page.keyboard.type("y")
    yield "and the page's own after it", page.input_value("#own") == "xy" and outer.input_value("#i") == "filledAb", None
    outer.select_option("#s", "two")
    outer.set_input_files("#f", {"name": "a.txt", "mimeType": "text/plain", "buffer": b"abc"})
    files = outer.evaluate("document.querySelector('#f').files[0].name")
    yield "a frame takes a file and a choice", files == "a.txt" and outer.input_value("#s") == "two", files
    outer.evaluate("""document.querySelector('#to').addEventListener('drop', e => {
        window.dropped = e.dataTransfer.getData('text') })""")
    outer.drag_and_drop("#from", "#to")
    yield "a drag works inside a frame", outer.evaluate("window.dropped") == "x", None
    outer.evaluate("setTimeout(() => alert('hello'), 0)")
    page.wait_for_timeout(500)
    yield "a frame's dialog is handled", dialogs == ["hello"], dialogs
    yield "its worker is reported", [w.url for w in page.workers] == ["/worker.js"], [w.url for w in page.workers]
    sum_ = page.workers[0].evaluate("() => 2 + 3") if page.workers else None
    yield "and evaluates", sum_ == 5, sum_

    inner.goto(other + "next")
    yield "a frame moves into another process", inner.title() == "next" and inner.url == other + "next", inner.url
    outer.goto(top + "next")
    yield "and back into the page's", outer.title() == "next" and outer.name == "outer", outer.url
    yield "which takes its own frames with it", inner.is_detached() and len(page.frames) == 2, len(page.frames)
    yield "and its worker", page.workers == [], len(page.workers)
    outer.goto(other + "middle")
    again = page.frame(name="inner")
    yield "and out once more", outer.title() == "middle" and again.title() == "inner", None
    page.evaluate("document.querySelector('#outer').remove()")
    page.wait_for_timeout(300)
    yield "a frame taken away is gone", outer.is_detached() and len(page.frames) == 1, len(page.frames)
    page.goto(other + "next")
    yield "the page moves on", page.title() == "next", page.url


def same_process(page, port):
    """Whether the page can tell that another site's frame shares its process.

    Two frames' clocks have one origin only in one process, so this asks the
    process table: the number of web-content processes the page brought up."""
    import os
    page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
    binary = os.path.realpath(resolve_binary())
    parents, names = {}, []
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            # The name, in parentheses, may hold spaces; the parent is the second field after it.
            parents[int(entry.name)] = int((entry / "stat").read_text().rpartition(")")[2].split()[1])
        except OSError:
            continue

    def started_here(pid):
        while pid in parents and pid != os.getpid():
            pid = parents[pid]
        return pid == os.getpid()

    for pid in filter(started_here, list(parents)):
        entry = Path("/proc") / str(pid)
        try:
            if os.path.dirname(os.path.realpath(entry / "exe")) == os.path.dirname(binary):
                names.append((entry / "comm").read_text().strip())
        except OSError:
            continue
    return names.count("Isolated Web Co") < 2, names


OVERRIDES = """() => ({touch: 'ontouchstart' in window, dark: matchMedia('(prefers-color-scheme: dark)').matches,
  contrast: matchMedia('(prefers-contrast: more)').matches, still: matchMedia('(prefers-reduced-motion)').matches,
  forced: matchMedia('(forced-colors: active)').matches, print: matchMedia('print').matches,
  scale: devicePixelRatio, online: navigator.onLine})"""


def settings(browser, port):
    """What the driver set on a page, in every document it goes on to show."""
    top, other = f"http://127.0.0.1:{port}/", f"http://localhost:{port}/"
    context = browser.new_context(has_touch=True, color_scheme="dark", contrast="more", reduced_motion="reduce",
                                  forced_colors="active", device_scale_factor=3, viewport={"width": 900, "height": 500})
    page = context.new_page()
    page.emulate_media(media="print")
    # Firefox prints in the light scheme, whatever the page's.
    want = {"touch": True, "dark": False, "contrast": True, "still": True, "forced": True, "print": True,
            "scale": 3, "online": True}
    page.goto(top + "next")
    yield "a page has its context's settings", page.evaluate(OVERRIDES) == want, page.evaluate(OVERRIDES)
    page.goto(other + "next")
    yield "and the next site it shows", page.evaluate(OVERRIDES) == want, page.evaluate(OVERRIDES)
    page.goto(top)
    seen = {f.name: f.evaluate(OVERRIDES) for f in page.frames}
    yield "and each frame of another site", len(seen) == 3 and all(v == want for v in seen.values()), seen
    page.goto(other + "next")
    page.emulate_media(media="screen")
    page.go_back()
    seen = page.evaluate(OVERRIDES)
    yield "a page from the cache has them as they are now", seen == {**want, "print": False, "dark": True}, seen
    where = """() => new Promise(done => navigator.geolocation.getCurrentPosition(
        at => done(at.coords.latitude), error => done('none'), {timeout: 1500, maximumAge: 0}))"""
    context.grant_permissions(["geolocation"])
    context.set_geolocation({"latitude": 12.5, "longitude": 1})
    page.goto(top + "next")
    set_, _ = page.evaluate(where), page.goto(other + "next")
    context.set_geolocation(None)
    page.go_back()
    cleared = page.evaluate(where)
    yield "and not one that was cleared meanwhile", set_ == 12.5 and cleared != 12.5, (set_, cleared)
    page.goto("data:text/html,hello")
    page.goto("about:blank")
    yield "about:blank is one navigation", page.url == "about:blank", page.url
    context.close()


def main() -> int:
    from camoucat.sync_api import Camoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    failed = []
    try:
        with Camoucat(executable_path=str(resolve_binary()), headless=True, os="linux") as browser:
            page = browser.new_page()
            shared, names = same_process(page, port)
            print(f"{'FAIL' if shared else 'ok'}  the other site's frame has its own process {names if shared else ''}")
            if shared:
                failed.append("site isolation")
            page.close()
            page = browser.new_page()
            page.set_default_timeout(15_000)
            try:
                for name, passed, detail in itertools.chain(checks(page, port), settings(browser, port)):
                    print(f"{'ok' if passed else 'FAIL'}  {name}" + ("" if passed else f": {detail}"), flush=True)
                    if not passed:
                        failed.append(name)
            except Exception as error:
                print(f"FAIL  stopped: {type(error).__name__}: {str(error)[:600]}")
                failed.append("stopped")
            page = browser.new_page(has_touch=True)
            page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
            frame = page.frame(name="outer")
            frame.evaluate("""document.querySelector('#b').addEventListener('touchstart', e => {
                window.touched = [e.touches[0].clientX, e.touches[0].clientY] })""")
            frame.tap("#b", position={"x": 10, "y": 12})
            touched = frame.evaluate("window.touched")
            print(f"{'ok' if near(touched, 42, 44) else 'FAIL'}  a tap lands in the frame: {touched}")
            if not near(touched, 42, 44):
                failed.append("tap")
        # There the driver holds the window itself, and the frame outlived its removal.
        with Camoucat(executable_path=str(resolve_binary()), headless=True, os="linux",
                      config={"disableWorldIsolation": True}, i_know_what_im_doing=True) as browser:
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/next")
            page.evaluate("""async url => { const frame = document.createElement('iframe'); frame.src = url;
                document.body.appendChild(frame); await new Promise(done => frame.onload = done); frame.remove() }""",
                          f"http://localhost:{port}/inner")
            page.wait_for_timeout(300)
            print(f"{'ok' if len(page.frames) == 1 else 'FAIL'}  a frame leaves without world isolation too: {len(page.frames)}")
            if len(page.frames) != 1:
                failed.append("no isolation")
    finally:
        server.shutdown()
    if failed:
        print(f"FAIL: {len(failed)} checks: {', '.join(failed)}")
        return 1
    print("PASS: sites are isolated, and Playwright follows the frames across processes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
