"""
Verify Playwright tracing records frame snapshots under Camoucat.

Issue #101: with snapshots enabled, the trace produced no frame snapshots.
Playwright's snapshotter is an init script in the default world, and it
iterates `documentOrShadowRoot.adoptedStyleSheets` for every frame. Under
Camoucat that world is a Cu.Sandbox with Xray vision, and through an Xray
wrapper the ObservableArray behind adoptedStyleSheets presents as a plain,
non-iterable object -- so the iteration throws, Playwright swallows the
error, and the snapshot is dropped. Firefox 159 reads an ObservableArray
through its Xray, which fixed it; this guards that it stays fixed.

Run against a specific build:
    CAMOUFOX_EXECUTABLE_PATH=/path/to/camoucat-bin python browser/tests/playwright/patches/tracing-frame-snapshots.py
(without the env var it uses the camoufox-managed browser download.)
Against an unpackaged objdir build, run `make -C browser stage-fonts` first: these launch
through AsyncCamoucat, which sets FONTCONFIG_FILE, and a build with no bundled
fonts fails startup in a way that surfaces as a confusing TargetClosedError.

What PASS means:
    * trace.trace inside the stopped trace zip contains frame-snapshot
      events (zero is the bug);
    * a snapshot carries the page's heading, so a snapshot was captured
      after set_content, not only for the initial blank page;
    * a snapshot carries the stylesheet adopted into the document and the
      one adopted into an open shadow root, so both adoptedStyleSheets
      accessors iterated instead of throwing midway through the frame;
    * the page counts no call to the getters and the array iterator it
      redefined, so it cannot tell that a trace reads its sheets, while its
      own read does count.
"""

import asyncio
import json
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List

from camoucat.async_api import AsyncCamoucat
from helpers import launch_kwargs

PAGE = """
<main id="target">snapshot-heading</main>
<button id="probe">probe</button>
<div id="host"></div>
<script>
  let calls = 0;
  const count = (object, name) => {
    const {get, set, value, ...rest} = Object.getOwnPropertyDescriptor(object, name);
    const counted = f => function() { calls++; return f.apply(this, arguments); };
    Object.defineProperty(object, name, value ? {...rest, value: counted(value)} : {...rest, get: counted(get), set});
  };
  const sheet = new CSSStyleSheet();
  sheet.replaceSync('h1 { margin-top: 7px; }');
  document.adoptedStyleSheets.push(sheet);

  const shadow = document.querySelector('#host').attachShadow({ mode: 'open' });
  shadow.innerHTML = '<span>shadow text</span>';
  const shadowSheet = new CSSStyleSheet();
  shadowSheet.replaceSync('span { margin-left: 9px; }');
  shadow.adoptedStyleSheets.push(shadowSheet);

  count(Document.prototype, 'adoptedStyleSheets');
  count(ShadowRoot.prototype, 'adoptedStyleSheets');
  count(CSSStyleSheet.prototype, 'cssRules');
  count(Array.prototype, Symbol.iterator);

  document.querySelector('#probe').addEventListener('click', () => {
    document.querySelector('#target').textContent = 'clicked';
    document.documentElement.dataset.traced = calls;
    document.adoptedStyleSheets;
    document.documentElement.dataset.own = calls;
  });
</script>
"""


def _check(results: Dict[str, Any], label: str, ok: bool, detail: str = "") -> None:
    results[label] = ok
    verdict = "PASS" if ok else "FAIL"
    suffix = f" ({detail})" if detail and not ok else ""
    print(f"  {verdict} {label:42} -> {detail or ok}{suffix}")


async def _run() -> bool:
    results: Dict[str, Any] = {}
    async with AsyncCamoucat(**launch_kwargs(os="linux")) as browser:
        context = await browser.new_context()
        await context.tracing.start(snapshots=True)
        page = await context.new_page()
        await page.set_content(PAGE)
        await page.click("#probe")
        traced, own = await page.evaluate(
            "[document.documentElement.dataset.traced, document.documentElement.dataset.own]")

        with tempfile.TemporaryDirectory() as tmp:
            trace_path = Path(tmp) / "trace.zip"
            await context.tracing.stop(path=str(trace_path))
            with zipfile.ZipFile(trace_path) as archive:
                lines = archive.read("trace.trace").decode("utf-8").splitlines()

    snapshots: List[str] = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "frame-snapshot":
            snapshots.append(line)

    print("\n=== tracing produced frame snapshots ===")
    _check(results, "frame-snapshot events present", len(snapshots) >= 1, f"{len(snapshots)} events")
    _check(
        results,
        "snapshot carries the page heading",
        any("snapshot-heading" in line for line in snapshots),
    )
    _check(
        results,
        "snapshot carries the adopted document sheet",
        any("margin-top: 7px" in line for line in snapshots),
    )
    _check(
        results,
        "snapshot carries the adopted shadow sheet",
        any("margin-left: 9px" in line for line in snapshots),
    )

    _check(results, "the page sees no read of its sheets", traced == "0", f"{traced} calls")
    _check(results, "the page's counter counts its own read", own == "1", f"{own} calls")

    return all(results.values())


async def main() -> int:
    passed = await _run()
    print()
    if passed:
        print("PASS: tracing records frame snapshots")
        return 0
    print("FAIL: tracing produced no usable frame snapshots")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
