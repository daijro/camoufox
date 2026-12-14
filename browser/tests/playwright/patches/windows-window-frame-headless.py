r"""
A headless window that claims Windows has the frame Windows gives a window.

Windows puts an invisible resize border on the left, right and bottom of a
window, inside its rect: stock Firefox reads outerWidth - innerWidth 16 and
mozInnerScreenX - screenX 8 at 100 %, and 12.8 and 6.4 at 250 %. The headless
widget had no frame at all, so a page told headless from a window by
subtracting two numbers. widget/headless (window-frame-headless.patch) adds it.

A Linux identity's frame is GNOME's: gnome-window-frame-headless.py.

    python browser/tests/playwright/patches/windows-window-frame-headless.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

GEOMETRY = ("() => [outerWidth, outerHeight, innerWidth, innerHeight, "
            "screenX, screenY, mozInnerScreenX, mozInnerScreenY]")
# (os, devicePixelRatio, the left frame stock Firefox reports there in CSS px)
CASES = [("windows", 1.0, 8.0), ("windows", 2.5, 6.4)]


def probe(binary, os_name, dpr):
    from camoucat.sync_api import Camoucat

    config = {"window.devicePixelRatio": dpr, "window.outerWidth": 1280, "window.outerHeight": 800,
              "window.screenX": 100, "window.screenY": 60,
              "screen.width": 1920, "screen.height": 1080, "screen.availWidth": 1920, "screen.availHeight": 1032,
              "screen.availLeft": 0, "screen.availTop": 0}
    with Camoucat(headless=True, os=os_name, executable_path=str(binary),
                  config=config, i_know_what_im_doing=True) as browser:
        page = browser.new_page()
        page.goto("about:blank")
        page.wait_for_timeout(6000)  # past the launcher's startup size hold
        return page.evaluate(GEOMETRY)


def main() -> int:
    binary = resolve_binary()
    failures = []
    for os_name, dpr, frame in CASES:
        (outer_width, outer_height, inner_width, inner_height,
         screen_x, screen_y, inner_x, inner_y) = got = probe(binary, os_name, dpr)
        print(f"  {os_name} dpr {dpr}: {got}")
        if abs(inner_x - screen_x - frame) > 0.01:
            failures.append(f"{os_name} dpr {dpr}: left frame {inner_x - screen_x:.2f}, stock {frame}")
        # innerWidth is whole CSS px, so the two borders are within one of it.
        if abs(outer_width - inner_width - 2 * frame) >= 1:
            failures.append(f"{os_name} dpr {dpr}: outerWidth - innerWidth {outer_width - inner_width}, "
                            f"stock {2 * frame}")
        # innerHeight is whole CSS px too.
        bottom = screen_y + outer_height - inner_y - inner_height
        if abs(bottom - frame) >= 1:
            failures.append(f"{os_name} dpr {dpr}: bottom frame {bottom:.2f}, stock {frame}")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: a headless window has the frame Windows gives a window")
    return 0


if __name__ == "__main__":
    sys.exit(main())
