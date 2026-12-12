"""
Verify that a launch keeps the browser's own directory in HOME hidden.

Firefox on Linux looks for its legacy home, ~/.mozilla, and creates it. A
build with its own profile name looks for that name instead, and upstream
dots it for Thunderbird only, so every launch created an empty ~/camoufox
beside the ~/.camoufox the profiles are kept in (#1172).

Run against a specific build:
    CAMOUFOX_EXECUTABLE_PATH=/path/to/camoufox-bin python browser/tests/playwright/patches/home-directory-hidden.py
(without the env var it uses the camoufox-managed browser download.)

What PASS means, after a launch with an empty directory as HOME:
    * the directory the browser made for itself there is .camoufox;
    * there is no camoufox beside it.
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402


async def main() -> int:
    from playwright.async_api import async_playwright

    binary = resolve_binary()
    print(f"Binary: {binary}")
    with tempfile.TemporaryDirectory() as home:
        async with async_playwright() as p:
            browser = await p.firefox.launch(
                executable_path=str(binary), headless=True, env={**os.environ, "HOME": home})
            page = await browser.new_page()
            await page.goto("about:blank")
            await browser.close()
        entries = sorted(os.listdir(home))
    print(f"  entries in HOME after the launch: {entries}")
    failures = []
    if ".camoufox" not in entries:
        failures.append("the launch made no ~/.camoufox")
    if "camoufox" in entries:
        failures.append("the launch made a visible ~/camoufox")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: the browser's directory in HOME is the hidden one")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
