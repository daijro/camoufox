"""
Driven presses count clicks as the claimed OS does.

The OS, not the page, decides a press's click count (`detail`): a press in
place soon after the last one counts up. People's recordings on stock 159.0
(private, a mouse and a touchpad on each OS) follow these rules, checked
against every recorded press:
- Windows: Firefox counts a press within 500 ms of the last one, unless the
  pointer moved 4 device pixels from the last release; Windows itself reports
  a press within 1 device pixel of the last single press as a double click,
  which sets the count to 2. Fifteen quick presses in place count
  1, 2, 3, 2, 3, ...
- macOS: a press within 500 ms and 3 points of the last one counts up, without
  bound.
- GTK counts 1, 2, 3 and starts again, within its default 400 ms and 5 pixels.
A driven press always reported the clickCount the client sent: 1 for every
page.click(), however quick and wherever.

The guard presses in place under each identity, then presses after a pause
and after a move. It replays the OS's rule over the gaps the page saw between
presses, because a 60 ms wait in the driver can reach the browser as more than
500 ms on a loaded machine, and then a count that starts again is right. A gap
within CLOCK_SLACK_MS of the limit may fall on either side by the browser's
clock, so there either count is accepted.

The identity's display scale is pinned to 1. Above it a driven pointer lands on
any device pixel of the CSS pixel asked for, as a mouse does
(docs/input-dispatch.md, "Device pixels"), so presses at one point reached the
page at 200 and 201, which the guard took for moves.

    python browser/tests/playwright/patches/driven-click-count.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import hidden_display, resolve_binary  # noqa: E402

PAGE = """<!doctype html><html><body style="margin:0;width:800px;height:600px"><script>
  const seen = [];
  for (const type of ['mousedown', 'mouseup', 'click'])
    addEventListener(type, (e) => {
      seen.push([type, e.detail, e.timeStamp, e.clientX]);
      document.body.dataset.seen = JSON.stringify(seen);
    }, true);
</script></body></html>"""
PRESSES = 8
OSES = ("windows", "macos", "linux")
# The time within which a press counts up, by OS (docs/input-dispatch.md).
CLICK_MS = {"windows": 500, "macos": 500, "linux": 400}
# The page's event times and the browser's own clock can differ by this much.
CLOCK_SLACK_MS = 50


def press_counts(os_name, count, single_here, soon, here):
    """The OS's count for a press, and whether it leaves a single press here.

    `here` is whether the press is where the last one was; every press of this
    guard is either in place or a move of 60 CSS pixels, far beyond each OS's
    distance.
    """
    soon = soon and here
    if os_name == "windows":
        # Windows reports a press by the last single press as a double click;
        # Firefox counts up any other quick press in place.
        if soon and single_here:
            return 2, False
        return (count + 1 if soon else 1), True
    if os_name == "macos":
        return (count + 1 if soon else 1), False
    return (count + 1 if soon and count < 3 else 1), False


def check_counts(os_name, downs):
    """The first press whose count the OS rule cannot give, or None.

    `downs` is [(detail, timeStamp, clientX)] per mousedown. Each state is
    (count, whether the last single press was here); a gap near the limit
    keeps both outcomes.
    """
    states = {(0, False)}
    last = None
    for i, (detail, at, x) in enumerate(downs):
        here = last is not None and x == last[1]
        gap = at - last[0] if last else float("inf")
        soon_options = {gap < CLICK_MS[os_name]}
        if abs(gap - CLICK_MS[os_name]) <= CLOCK_SLACK_MS:
            soon_options = {True, False}
        nexts = set()
        for count, single_here in states:
            for soon in soon_options:
                got, single = press_counts(os_name, count, single_here and here, soon, here)
                if got == detail:
                    nexts.add((got, single))
        if not nexts:
            return f"press {i + 1} ({gap:.0f} ms after the last) counted {detail}"
        states = nexts
        last = (at, x)
    return None


def probe(binary, os_name):
    from camoucat.sync_api import Camoucat

    with Camoucat(executable_path=str(binary), headless=False, os=os_name,
                  config={"window.devicePixelRatio": 1}, i_know_what_im_doing=True) as browser:
        page = browser.new_page()
        page.set_content(PAGE)
        page.mouse.move(200, 200)
        for _ in range(PRESSES):
            page.mouse.click(200, 200)
            page.wait_for_timeout(60)
        page.wait_for_timeout(700)
        page.mouse.click(200, 200)
        page.mouse.move(260, 200)
        page.mouse.click(260, 200)
        page.wait_for_timeout(100)
        return page.evaluate("() => JSON.parse(document.body.dataset.seen || '[]')")


def main() -> int:
    failures = []
    with hidden_display("2800x1800"):
        seen = {os_name: probe(resolve_binary(), os_name) for os_name in OSES}
    for os_name in OSES:
        downs = [(d, at, x) for t, d, at, x in seen[os_name] if t == "mousedown"]
        counts = [d for d, _, _ in downs]
        if len(downs) != PRESSES + 2:
            failures.append(f"{os_name}: {len(downs)} presses reached the page, not {PRESSES + 2}")
        elif problem := check_counts(os_name, downs):
            failures.append(f"{os_name}: presses counted {counts}; {problem}, which the OS would not")
        for kind in ("mouseup", "click"):
            got = [d for t, d, _, _ in seen[os_name] if t == kind]
            if got != counts:
                failures.append(f"{os_name}: {kind} detail {got}, its press counted {counts}")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: driven presses count clicks as each OS does")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
