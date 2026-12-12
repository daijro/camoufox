"""
Verify that a driver can open Firefox's own about: pages.

about:config, about:debugging and the other privileged pages load in the
parent process with the system principal. There the page agent used to fail
to start (it redeclared a class the browser side had loaded, asked for a drag
service a headless parent does not have, and built its execution world from
a principal the system principal cannot join), so goto() timed out on every
about: page and none could be evaluated (#1108).

Run against a specific build:
    CAMOUFOX_EXECUTABLE_PATH=/path/to/camoufox-bin python browser/tests/playwright/patches/about-pages-load.py
(without the env var it uses the camoufox-managed browser download.)

What PASS means, for each page, each on a new page of one browser:
    * goto() returns, with the page at that URL (whatever fragment the page
      then gives itself: about:debugging routes to #/setup once it has loaded);
    * an evaluation in the page reads its document;
    * a web page opened afterwards in the same tab loads and evaluates.
"""

import asyncio
import sys
from urllib.parse import urldefrag

from camoufox.async_api import AsyncCamoufox
from helpers import launch_kwargs

ABOUT_PAGES = ("about:config", "about:debugging", "about:robots", "about:license")
WEB_URL = "https://about-pages.camoufox.test/"
# A working load takes well under a second; a page agent that never starts
# leaves goto() waiting for its whole timeout.
TIMEOUT_MS = 15_000


async def main() -> int:
    passed = True
    async with AsyncCamoufox(**launch_kwargs(os="linux")) as browser:
        for url in ABOUT_PAGES:
            page = await browser.new_page()
            await page.route(WEB_URL, lambda route: route.fulfill(
                status=200, content_type="text/html", body="<title>web</title>"))
            try:
                await page.goto(url, timeout=TIMEOUT_MS)
                href = await asyncio.wait_for(page.evaluate("document.documentURI"), TIMEOUT_MS / 1000)
                print(f"{url}: loaded, document is {href!r}")
                if urldefrag(page.url).url != url or urldefrag(href).url != url:
                    passed = False
                    print(f"  FAIL: expected {url!r}, page.url is {page.url!r}")
                await page.goto(WEB_URL, timeout=TIMEOUT_MS)
                title = await asyncio.wait_for(page.evaluate("document.title"), TIMEOUT_MS / 1000)
                if title != "web":
                    passed = False
                    print(f"  FAIL: the web page after it has title {title!r}")
            except Exception as e:
                passed = False
                print(f"  FAIL: {url}: {type(e).__name__}: {str(e).splitlines()[0]}")
            await page.close()

    print("PASS: about: pages load and evaluate" if passed else "FAIL: about: pages")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
