"""
Verify that Camoucat's own UI shows its logos and that pages still load Firefox's.

Any page can load chrome://branding/content/, so that directory is stock
Firefox's, byte for byte. branding-ui.patch makes the processes that run only
browser UI read the same names from branding-ui/ instead. A web process that
did so would show a page Camoucat's logo, which no Firefox has. The patch does
the same for Firefox's mascot and logo elsewhere in chrome:// (kFirefoxArt).

Run against a specific build:
    CAMOUCAT_EXECUTABLE_PATH=/path/to/camoucat-bin python browser/tests/playwright/patches/browser-ui-branding.py

What PASS means:
    * both directories ship the same file names, and the logos differ;
    * a web page renders each logo as Firefox's file, also after the browser's
      own pages have rendered Camoucat's;
    * about:preferences (the parent process) and about:privatebrowsing (the
      privileged about process) render each as Camoucat's file;
    * each kFirefoxArt image is Camoucat's logo in those two, and never in a web
      page. PRIVATE_PACKAGES load in about:preferences alone, as in Firefox;
    * a page that follows a redirect to a logo gets an error, as in Firefox:
      redirects are opened by the parent process.
"""

import asyncio
import base64
import http.server
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from camoucat.async_api import AsyncCamoucat
from helpers import launch_kwargs, resolve_binary

LOGOS = ("about-logo.png", "about-logo@2x.png", "about-logo-private.png", "icon64.png", "icon128.png")
BROWSER_PAGES = ("about:preferences", "about:privatebrowsing")
ART_LOGO = "chrome://branding/content/about-logo.svg"
PATCH = Path(__file__).resolve().parents[3] / "patches" / "branding-ui.patch"
# The packages of kFirefoxArt that are not contentaccessible: only a page with
# the system principal, which about:privatebrowsing does not have, loads them.
PRIVATE_PACKAGES = ("devtools", "mozapps")

SHOW = """src => new Promise(resolve => {
  const img = document.createElement('img');
  img.id = 'logo-under-test';
  img.style = 'position: fixed; inset: 0 auto auto 0; width: 64px; height: 64px; background: white; z-index: 2147483647';
  img.onload = () => resolve(true);
  img.onerror = () => resolve(false);
  img.src = src;
  document.getElementById(img.id)?.remove();
  document.documentElement.append(img);
})"""


def shipped(directory: str) -> dict:
    """File name -> bytes of one branding directory, from the jar or the unpackaged tree."""
    root = resolve_binary().parent / "browser"
    path = f"chrome/browser/content/{directory}"
    with tempfile.TemporaryDirectory() as tmp:
        if (root / "omni.ja").exists():
            # zipfile cannot open an optimized jar; unzip does, with a warning exit.
            subprocess.run(["unzip", "-qo", str(root / "omni.ja"), f"{path}/*", "-d", tmp], capture_output=True)
            root = Path(tmp)
        return {f.name: f.read_bytes() for f in (root / path).iterdir()}


def firefox_art() -> list:
    """The chrome:// URLs in the patch's kFirefoxArt."""
    return ["chrome://" + path for path in re.findall(r'^\+    "(.+)"_ns,$', PATCH.read_text(), re.M)]


def is_private(url: str) -> bool:
    return url.split("/")[2] in PRIVATE_PACKAGES


class Site(http.server.BaseHTTPRequestHandler):
    """A page, an image, and a redirect to each of the image and a logo."""

    image = b""
    redirects = {"/to-image": "/image", "/to-logo": f"chrome://branding/content/{LOGOS[0]}"}

    def do_GET(self):
        target = self.redirects.get(self.path)
        self.send_response(302 if target else 200)
        if target:
            self.send_header("Location", target)
        self.send_header("Content-Type", "image/png" if self.path == "/image" else "text/html")
        self.end_headers()
        if not target:
            self.wfile.write(self.image if self.path == "/image" else b"<!doctype html>")

    def log_message(self, *_args):
        pass


async def render(page, src: str):
    """The pixels `src` draws in `page`, or None if it does not load."""
    if not await page.evaluate(SHOW, src):
        return None
    return await page.screenshot(clip={"x": 0, "y": 0, "width": 64, "height": 64})


async def main() -> int:
    firefox, camoucat = shipped("branding"), shipped("branding-ui")
    failures = []
    if firefox.keys() != camoucat.keys():
        failures.append(f"the directories differ in {sorted(firefox.keys() ^ camoucat.keys())}")
    failures += [f"{name} is the same file in both" for name in LOGOS if firefox[name] == camoucat[name]]

    Site.image = firefox[LOGOS[0]]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"

    async with AsyncCamoucat(**launch_kwargs(os="linux")) as browser:
        web = await browser.new_page()
        await web.goto(site)

        async def drawn(files: dict) -> dict:
            return {name: await render(web, "data:image/png;base64," + base64.b64encode(files[name]).decode())
                    for name in LOGOS}

        expected = {"Firefox": await drawn(firefox), "Camoucat": await drawn(camoucat)}

        async def check(page, where: str, whose: str) -> None:
            for name in LOGOS:
                got = await render(page, f"chrome://branding/content/{name}")
                actual = next((who for who, files in expected.items() if files[name] == got), "neither's")
                print(f"{where}: {name} is {actual}")
                if actual != whose:
                    failures.append(f"{where} shows {actual} {name}, expected {whose}")

        art = firefox_art()
        if not art:
            failures.append(f"no kFirefoxArt in {PATCH}")
        camoucat_art = []

        await check(web, "web page", "Firefox")
        for url in BROWSER_PAGES:
            page = await browser.new_page()
            await page.goto(url)
            await check(page, url, "Camoucat")
            logo = await render(page, ART_LOGO)
            camoucat_art.append(logo)
            for src in art:
                expected_art = None if is_private(src) and url != "about:preferences" else logo
                if await render(page, src) != expected_art:
                    failures.append(f"{url} {'does not show' if expected_art else 'loads'} Camoucat's logo for {src}")
        for src in art:
            got = await render(web, src)
            if got in camoucat_art or (got is None) != is_private(src):
                failures.append(f"web page: {src} is {'missing' if got is None else 'not what Firefox gives a page'}")
        print(f"{len(art)} mascot and logo images checked in the browser's pages and a web page")
        await check(web, "web page afterwards", "Firefox")
        if await render(web, f"{site}/to-image") is None:
            failures.append("a page could not follow a redirect to an ordinary image")
        if await render(web, f"{site}/to-logo") is not None:
            failures.append("a page followed a redirect to a chrome:// logo")

    for failure in failures:
        print(f"FAIL: {failure}")
    if not failures:
        print("PASS: the browser's UI shows Camoucat's logos, pages load Firefox's")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
