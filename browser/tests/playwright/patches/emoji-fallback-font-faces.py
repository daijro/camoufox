r"""
Emoji fallback opens one font per font file, not one per named instance (#1198).

To draw a character as emoji (U+FE0F, or emoji by default), font fallback asks
each face of a family that has the character whether its glyph is in color.
Firefox made a whole gfxFont for every face to ask, and fontconfig lists each
named instance of a variable font as a face. The macOS bundle's System Font
(SFNS.ttf) has 369 named instances and covers U+26A0, so one "⚠️" on a page
made 370 fonts from one file: about 800 MB in the content process. The answer
is the same for every face of one file, so it is now asked once per file.

The guard loads a page showing "⚠️" as a macOS identity and counts how many
times the tab's content processes map any one font file. Before the fix
SFNS.ttf was mapped 741 times (each font opens its file twice); with it no file
is mapped more than a few times. Linux only: it reads /proc/<pid>/maps.

    python browser/tests/playwright/patches/emoji-fallback-font-faces.py
"""

import collections
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

# A correct fallback maps each font file a few times; the bug mapped one 741.
MAPPINGS_LIMIT = 50
# Fallback runs after the first layout, once the families' character maps load
# (2-3 s after the page did, before the fix), so the count is watched this long.
WATCH_S = 30

# A web page, not about:blank, which falls back through other fonts.
PAGE = "<!doctype html><html lang=en><p>\u26a0\ufe0f</p>"
FONT_SUFFIXES = (".ttf", ".ttc", ".otf", ".otc")


def most_mapped_font(psutil):
    """(count, file name) of the font file mapped most often into one tab process."""
    best = (0, "")
    for proc in psutil.Process().children(recursive=True):
        try:
            cmdline = proc.cmdline()
            if "-contentproc" not in cmdline or "tab" not in cmdline:
                continue
            with open(f"/proc/{proc.pid}/maps", encoding="utf-8", errors="replace") as maps:
                fields = [line.split(None, 5) for line in maps]
        except (psutil.Error, FileNotFoundError, ProcessLookupError):
            continue  # a process that exited between the listing and the read
        counts = collections.Counter(f[5].strip() for f in fields
                                     if len(f) == 6 and f[5].strip().lower().endswith(FONT_SUFFIXES))
        if counts:
            path, count = counts.most_common(1)[0]
            best = max(best, (count, Path(path).name))
    return best


def main() -> int:
    import psutil
    from camoucat.sync_api import Camoucat

    with Camoucat(**launch_kwargs(os="macos", i_know_what_im_doing=True)) as browser:
        page = browser.new_page()
        page.route("http://emoji.test/", lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=PAGE))
        page.goto("http://emoji.test/")
        deadline = time.monotonic() + WATCH_S
        worst = (0, "")
        while time.monotonic() < deadline and worst[0] <= MAPPINGS_LIMIT:
            page.evaluate("document.body.offsetHeight")
            worst = max(worst, most_mapped_font(psutil))
            time.sleep(0.5)

    count, name = worst
    print(f"  rendering U+26A0 U+FE0F, the most-mapped font file was {name or '-'}: {count} mappings")
    if count > MAPPINGS_LIMIT:
        print(f"FAIL: emoji fallback made a font for every face of a family (limit {MAPPINGS_LIMIT})")
        return 1
    if not count:
        print("FAIL: no font file was mapped into a tab process, so nothing was measured")
        return 1
    print("PASS: emoji fallback asks each font file once.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
