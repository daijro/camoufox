r"""
A global navigator.userAgent in CAMOU_CONFIG is what the window reports too.

A plain Playwright launch with only that one config key set -- no launcher,
no per-context setter -- sends the configured value as the HTTP User-Agent
header and in workers, so the window reporting the stock binary's value
instead is a disagreement a page reads in one line (#1170). The window
getter must fall back to the global config like its siblings
(appVersion, platform, oscpu) and like the worker getter do.

    python browser/tests/playwright/patches/navigator-user-agent-global-config.py
"""

import asyncio
import http.server
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

USER_AGENT = "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:161.0) Gecko/20100101 Firefox/161.0"

PAGE = b"""<!doctype html><meta charset=utf-8><body><script>
(async () => {
  const src = 'postMessage(navigator.userAgent)';
  const w = new Worker(URL.createObjectURL(new Blob([src])));
  const worker = await new Promise(r => { w.onmessage = e => r(e.data); });
  document.documentElement.dataset.probe = JSON.stringify({
    window: navigator.userAgent,
    worker,
  });
})();
</script></body>"""


class _Server(http.server.BaseHTTPRequestHandler):
    user_agent: Optional[str] = None

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        _Server.user_agent = self.headers.get("User-Agent")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


async def probe(binary: Path, url: str) -> Dict[str, Any]:
    from playwright.async_api import async_playwright

    # Only the one global key, and nothing inherited that could also set it.
    env = {k: v for k, v in os.environ.items() if not k.startswith("CAMOU_CONFIG")}
    env["CAMOU_CONFIG_1"] = json.dumps({"navigator.userAgent": USER_AGENT})
    async with async_playwright() as playwright:
        browser = await playwright.firefox.launch(
            executable_path=str(binary), headless=True, env=env
        )
        try:
            page = await browser.new_page()
            await page.goto(url)
            result = await page.wait_for_function(
                "() => document.documentElement.dataset.probe"
            )
            return json.loads(await result.json_value())
        finally:
            await browser.close()


async def main() -> int:
    binary = resolve_binary()
    print(f"Binary: {binary}")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        seen = await probe(binary, url)
    finally:
        server.shutdown()

    failures: List[str] = []
    for label, got in (
        ("window navigator.userAgent", seen["window"]),
        ("worker navigator.userAgent", seen["worker"]),
        ("HTTP User-Agent header", _Server.user_agent),
    ):
        print(f"  {label}: {got}")
        if got != USER_AGENT:
            failures.append(f"{label} is {got!r}, expected the configured {USER_AGENT!r}")

    print()
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: window, worker and the HTTP header all carry the global navigator.userAgent.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
