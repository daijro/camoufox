r"""
requestPointerLock({unadjustedMovement: true}) answers as the claimed OS does.

Firefox checks whether the widget supports unadjusted (raw) movement before it
checks for a user gesture. Stock Windows and macOS Firefox support it, so a
request made outside an input handler rejects with NotAllowedError; GTK does
not, so stock Linux rejects with NotSupportedError. A headless widget supports
it on no OS, so headless Camoucat on a Mac answered with Linux's error, and so
did a Windows identity on Linux: one call a page makes with no prompt.

Measured on stock Firefox 158 on Windows 11 and on Linux, and on stock 159 on
macOS. A Linux host checks all three; another host its own OS, headless.

    python browser/tests/playwright/patches/pointer-lock-unadjusted.py
"""

import platform
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

READ = """async () => {
  const el = document.body.appendChild(document.createElement('div'));
  try {
    await el.requestPointerLock({unadjustedMovement: true});
    return 'locked';
  } catch (e) {
    return e.name;
  }
}"""

EXPECTED = {"windows": "NotAllowedError", "macos": "NotAllowedError", "linux": "NotSupportedError"}


def main() -> int:
    from camoucat.sync_api import Camoucat

    host = {"Darwin": "macos", "Windows": "windows"}.get(platform.system())
    failures = []
    for os_name, expected in EXPECTED.items():
        if host and os_name != host:
            continue
        with Camoucat(**launch_kwargs(os=os_name, headless=True, i_know_what_im_doing=True)) as browser:
            page = browser.new_page()
            page.set_content("<p>x</p>")
            seen = page.evaluate(READ)
        print(f"  {os_name:8s} {seen}")
        if seen != expected:
            failures.append(f"{os_name}: {seen}, stock {os_name} says {expected}")

    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: an unadjusted pointer lock without a gesture fails as on the claimed OS.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
