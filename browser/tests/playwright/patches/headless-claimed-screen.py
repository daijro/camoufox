"""
A headless browser's screen is the one the identity claims, where it claims it.

Firefox keeps popups, window.open and fullscreen inside its screen. Headless
Firefox reported a fixed 1366x768 one whatever the identity claimed, and the
window itself is placed at the identity's window.screenX/screenY
(CamoucatWindow.sys.mjs), so on an identity with a 2560x1440 screen and its
window at x 1298, a date picker opened next to its input was pushed back inside
x 1366, off the input. On the launcher's virtual display the X screen is 1x1,
and the same screen stands in for it.

That screen's available rect comes from screen.avail*, which are desktop
coordinates: BrowserForge draws that identity on a second monitor, at availLeft 1920.
Taken as they were, they left a 640 px available strip at x 1920 inside a
screen at the origin, and the picker opened 630 px right of its input.
popup-covered-click.py failed on about one identity in twenty that way.

The guard launches with that screen and window position, on the first monitor
and on the second, headless and on the virtual display. It opens a date picker
and checks that it comes to cover the element under it: a mouse move there
stops reaching the page.

    python browser/tests/playwright/patches/headless-claimed-screen.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

# The identity popup-covered-click.py failed on, on the first monitor; SCREENS adds the second.
CONFIG = {
    "screen.width": 2560, "screen.height": 1440,
    "screen.availLeft": 0, "screen.availTop": 0,
    "screen.availWidth": 2560, "screen.availHeight": 1440,
    "window.outerWidth": 1262, "window.outerHeight": 1384,
    "window.screenX": 1298, "window.screenY": 44,
}
SCREENS = {"first monitor": 0, "second monitor": 1920}
MODES = (True, "virtual")
# The picker opens under the date input in the page's top-left corner and covers #t.
PAGE = """<!doctype html><html><body style="margin:0">
<input id="d" type="date">
<div id="t" style="position:absolute;left:60px;top:40px;width:200px;height:100px">t</div>
<script>
const t = document.getElementById('t');
t.addEventListener('mousemove', (e) => { t.dataset.moved = e.clientX + ',' + e.clientY; });
document.getElementById('d').addEventListener('click', () => {
  document.getElementById('d').showPicker();
  document.documentElement.dataset.picker = '';
});
</script></body></html>"""
# A picker that opens covers #t within a frame or two.
DEADLINE_S = 10


def covered(page) -> bool:
    """Whether a mouse move over #t stops reaching the page before the deadline."""
    end = time.monotonic() + DEADLINE_S
    i = 0
    while time.monotonic() < end:
        x, y = 150 + i % 2 * 20, 90
        i += 1
        page.mouse.move(x, y)
        seen = page.evaluate("""([x, y]) => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(
            () => r(document.getElementById('t').dataset.moved === `${x},${y}`))))""", [x, y])
        if not seen:
            return True
    return False


def probe(headless, avail_left) -> bool:
    from camoucat.sync_api import Camoucat

    config = {**CONFIG, "screen.availLeft": avail_left}
    with Camoucat(**launch_kwargs(headless=headless, os="linux", config=config,
                                  i_know_what_im_doing=True)) as browser:
        page = browser.new_page()
        page.route("https://picker.camoucat.test/", lambda route: route.fulfill(
            content_type="text/html", body=PAGE))
        page.goto("https://picker.camoucat.test/")
        page.locator("#d").click()
        page.wait_for_selector("html[data-picker]", state="attached")
        return covered(page)


def main() -> int:
    failures = []
    for headless in MODES:
        for name, avail_left in SCREENS.items():
            ok = probe(headless, avail_left)
            where = f"headless={headless!r}, {name} (availLeft {avail_left})"
            print(f"  {where}: {'covered' if ok else 'not covered'}")
            if not ok:
                failures.append(where)
    for where in failures:
        print(f"FAIL: {where}: the date picker did not cover the element under it within {DEADLINE_S} s")
    if failures:
        return 1
    print("PASS: a headless window's popups open inside the screen the identity claims")
    return 0


if __name__ == "__main__":
    sys.exit(main())
