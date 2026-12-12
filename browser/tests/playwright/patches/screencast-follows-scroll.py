"""
Verify that a screencast frame shows what the page shows after it scrolls.

The screencast draws each frame with WindowGlobalParent.drawSnapshot(). Given
a rect, that renders the rect of the document, so a rect at the origin drew
the top of the page however far it had scrolled, with position:fixed content
moved down by the scroll offset. A frame has to be the visible viewport, as
page.screenshot() is (#1187).

Run against a specific build:
    CAMOUFOX_EXECUTABLE_PATH=/path/to/camoucat-bin python browser/tests/playwright/patches/screencast-follows-scroll.py
(without the env var it uses the camoufox-managed browser download.)

What PASS means, on a page scrolled 400px down, at device scale 1 and 2:
    * the fixed header is at the top of the frame;
    * below it the frame shows the content that is 400px down the document,
      not the content at the document's top.
"""

import asyncio
import base64
import sys

from camoucat.async_api import AsyncCamoucat
from helpers import launch_kwargs

WIDTH, HEIGHT = 800, 600
SCROLL_Y = 400
# The top 400px of the document is blue and everything below it red, under a
# fixed lime header 80px tall. Scrolled 400px, the viewport is lime then red.
PAGE = """<!doctype html><style>
  html { scrollbar-width: none }
  body { margin: 0; height: 4000px; background: rgb(0,0,255) }
  header { position: fixed; top: 0; width: 100%; height: 80px; background: rgb(0,255,0); z-index: 1 }
  main { position: absolute; top: 400px; width: 100%; height: 3600px; background: rgb(255,0,0) }
</style><header></header><main></main>"""
# Decodes a JPEG and names the colour at each sampled row of its middle column.
SAMPLE = """async ([b64, rows]) => {
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const bitmap = await createImageBitmap(new Blob([bytes], {type: 'image/jpeg'}));
  const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
  const ctx = canvas.getContext('2d');
  ctx.drawImage(bitmap, 0, 0);
  const name = ([r, g, b]) => g > 180 && r < 90 && b < 90 ? 'lime'
    : r > 180 && g < 90 && b < 90 ? 'red' : b > 180 && r < 90 && g < 90 ? 'blue' : `rgb(${r},${g},${b})`;
  return rows.map(fraction =>
    name(ctx.getImageData(bitmap.width >> 1, Math.floor(bitmap.height * fraction), 1, 1).data));
}"""
# Rows 40px and 300px down an 800x600 viewport: inside the header, and below it.
ROWS = [40 / HEIGHT, 300 / HEIGHT]
EXPECTED = ["lime", "red"]
DEADLINE_S = 20


async def _frame_after_scroll(browser, scale):
    context = await browser.new_context(
        viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=scale)
    page = await context.new_page()
    await page.set_content(PAGE)
    await page.evaluate(f"scrollTo(0, {SCROLL_Y})")
    # Frames taken before the scroll painted are still of the top of the page:
    # wait for one that follows two painted frames of the scrolled page.
    await page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    frames = asyncio.Queue()
    await page.screencast.start(
        size={"width": WIDTH, "height": HEIGHT}, on_frame=lambda frame: frames.put_nowait(frame))
    frame = await asyncio.wait_for(frames.get(), DEADLINE_S)
    await page.screencast.stop()
    data = frame["data"] if isinstance(frame, dict) else frame.data
    reader = await context.new_page()
    colours = await reader.evaluate(SAMPLE, [base64.b64encode(data).decode(), ROWS])
    await context.close()
    return colours


async def main() -> int:
    passed = True
    async with AsyncCamoucat(**launch_kwargs(os="linux")) as browser:
        for scale in (1, 2):
            colours = await _frame_after_scroll(browser, scale)
            print(f"device scale {scale}: header row is {colours[0]}, row below it is {colours[1]}")
            if colours != EXPECTED:
                passed = False
                print(f"  FAIL: expected {EXPECTED}")

    print("PASS: screencast frames follow the page's scroll" if passed else
          "FAIL: screencast frames ignore the page's scroll")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
