r"""
Emoji fallback opens one font per font file, not one per named instance (#1198).

To draw a character as emoji (U+FE0F, or emoji by default), font fallback asks
each face of a family that has the character whether its glyph is in color.
Firefox made a whole gfxFont for every face to ask, and fontconfig lists each
named instance of a variable font as a face. The macOS bundle's System Font
(SFNS.ttf) has 369 named instances and covers U+26A0, so one "⚠️" on a page
made 370 fonts from one file: about 800 MB in the content process. The answer
is the same for every face of one file, so it is now asked once per file.

The guard loads a page showing "⚠️" as a macOS identity and checks that the
tab's content process grew by less than GROWTH_LIMIT_MB. Before the fix it grew
by about 780 MB on Linux.

    python browser/tests/playwright/patches/emoji-fallback-font-faces.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

# A correct fallback makes a handful of fonts; the bug made 370 of one file.
GROWTH_LIMIT_MB = 150
# Fallback finishes after the first layout, once the families' character maps
# load (2-3 s after the page did, before the fix), so growth is polled this long.
DEADLINE_S = 30

# Web pages, not about:blank, which falls back through other fonts.
PAGES = {
    "http://emoji.test/plain": "<!doctype html><html lang=en><p>plain text</p>",
    "http://emoji.test/emoji": "<!doctype html><html lang=en><p>\u26a0\ufe0f</p>",
}


def content_rss(psutil):
    """RSS of each of this process's descendant tab processes, by pid."""
    out = {}
    for proc in psutil.Process().children(recursive=True):
        try:
            cmdline = proc.cmdline()
            if "-contentproc" in cmdline and "tab" in cmdline:
                out[proc.pid] = proc.memory_info().rss
        except psutil.Error:
            pass
    return out


def main() -> int:
    import psutil
    from camoufox.sync_api import Camoufox

    with Camoufox(**launch_kwargs(os="macos", i_know_what_im_doing=True)) as browser:
        page = browser.new_page()
        page.route("http://emoji.test/*", lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=PAGES[route.request.url]))
        page.goto("http://emoji.test/plain")
        page.evaluate("document.body.offsetHeight")
        before = content_rss(psutil)
        page.goto("http://emoji.test/emoji")
        deadline = time.monotonic() + DEADLINE_S
        growth = 0.0
        while time.monotonic() < deadline and growth < GROWTH_LIMIT_MB:
            page.evaluate("document.body.offsetHeight")
            after = content_rss(psutil)
            growth = max(after[pid] - before.get(pid, after[pid]) for pid in after) / 2**20
            time.sleep(0.5)

    print(f"  the tab's content process grew {growth:.0f} MB rendering U+26A0 U+FE0F")
    if growth >= GROWTH_LIMIT_MB:
        print(f"FAIL: emoji fallback made a font for every face of a family "
              f"(limit {GROWTH_LIMIT_MB} MB)")
        return 1
    print("PASS: emoji fallback asks each font file once.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
