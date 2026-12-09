"""
VideoFrame copyTo of a canvas-sourced frame returns protected pixels.

With canvas protection on (the launchers' canvas placeholder for a
cross-OS identity, forced here with canvas_noise=True), getImageData
returns random placeholder data. A VideoFrame built from the same
canvas returned the exact drawn pixels from copyTo: neither
VideoFrame::CopyTo nor the constructors consulted
CanvasUtils::ImageExtractionResult, so a page could read the
unprotected canvas through WebCodecs and the two readbacks disagreed
about the same content. webcodecs-canvas-protection.patch applies the
same extraction decision to the snapshot surface at construction, for
HTMLCanvasElement, OffscreenCanvas and ImageBitmap sources, so copyTo
(and encoding) agree with canvas readback.

The probe draws a deterministic per-pixel pattern, then compares
getImageData and VideoFrame(...).copyTo against the drawn colours for
each source. Protected readback differs from the drawn pattern in
most channels and differs between two reads; unprotected readback
matches the pattern exactly.

    python browser/tests/playwright/patches/video-frame-canvas-protection.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

# 64x64 canvas: 12288 colour channels, 16384 bytes. Placeholder data is
# random, so about 255/256 of channels differ from the drawn pattern
# and two reads differ in almost every byte. Half is a wide margin
# that unprotected (exact) readback, at zero, cannot reach.
SIZE = 64
CHANNELS = SIZE * SIZE * 3
BYTES = SIZE * SIZE * 4
MIN_WRONG = CHANNELS // 2
MIN_DIFFER = BYTES // 2

PROBE = """<body><script>
(async () => {
  const W = 64, H = 64;
  const drawn = (x, y) => [(x * 37 + y * 11) % 256, (x * 5 + y * 91) % 256, (x * 13 + y * 7) % 256];
  const fill = (ctx) => {
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
      const [r, g, b] = drawn(x, y);
      ctx.fillStyle = `rgb(${r},${g},${b})`;
      ctx.fillRect(x, y, 1, 1);
    }
  };
  // BGRA: bytes are [b, g, r, a] per pixel.
  const wrongBGRA = (bytes) => {
    let wrong = 0;
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
      const [r, g, b] = drawn(x, y), o = (y * W + x) * 4;
      wrong += (bytes[o + 2] !== r) + (bytes[o + 1] !== g) + (bytes[o] !== b);
    }
    return wrong;
  };
  const differ = (a, b) => {
    let n = 0;
    for (let i = 0; i < a.length; i++) n += a[i] !== b[i];
    return n;
  };
  const copyFrame = async (makeFrame) => {
    const copied = async () => {
      const frame = makeFrame();
      const buf = new Uint8Array(W * H * 4);
      await frame.copyTo(buf, {format: 'BGRA'});
      frame.close();
      return buf;
    };
    const first = await copied(), second = await copied();
    return {wrong: wrongBGRA(first), differ: differ(first, second)};
  };

  const out = {};
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = W;
  const ctx = canvas.getContext('2d');
  fill(ctx);
  const image1 = ctx.getImageData(0, 0, W, H).data;
  const image2 = ctx.getImageData(0, 0, W, H).data;
  let imageWrong = 0;
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const [r, g, b] = drawn(x, y), o = (y * W + x) * 4;
    imageWrong += (image1[o] !== r) + (image1[o + 1] !== g) + (image1[o + 2] !== b);
  }
  out.imageData = {wrong: imageWrong, differ: differ(image1, image2)};
  out.canvas = await copyFrame(() => new VideoFrame(canvas, {timestamp: 0}));

  const offscreen = new OffscreenCanvas(W, H);
  fill(offscreen.getContext('2d'));
  out.offscreen = await copyFrame(() => new VideoFrame(offscreen, {timestamp: 0}));

  const bitmap = await createImageBitmap(canvas);
  out.bitmap = await copyFrame(() => new VideoFrame(bitmap, {timestamp: 0}));
  bitmap.close();

  document.body.dataset.r = JSON.stringify(out);
})().catch(e => { document.body.dataset.r = JSON.stringify({error: String(e)}); });
</script></body>"""


def main() -> int:
    from camoufox.sync_api import Camoufox

    with Camoufox(**launch_kwargs(os="windows", canvas_noise=True,
                                  i_know_what_im_doing=True)) as browser:
        page = browser.new_page()
        page.set_content(PROBE)
        page.wait_for_function("() => document.body.dataset.r")
        got = json.loads(page.get_attribute("body", "data-r"))

    if "error" in got:
        print(f"FAIL: probe raised {got['error']}")
        return 1

    failures = []
    sane = got["imageData"]["wrong"] > MIN_WRONG and got["imageData"]["differ"] > MIN_DIFFER
    if not sane:
        failures.append(
            f"getImageData is not placeholder-protected (wrong={got['imageData']['wrong']}, "
            f"differ={got['imageData']['differ']}); canvas_noise=True did not take effect")
    for source in ("canvas", "offscreen", "bitmap"):
        wrong, differ = got[source]["wrong"], got[source]["differ"]
        print(f"{source}: copyTo wrong={wrong}/{CHANNELS}, two reads differ={differ}/{BYTES}")
        if wrong <= MIN_WRONG:
            failures.append(f"{source}: VideoFrame.copyTo returns the drawn pixels (wrong={wrong})")
        if sane and differ <= MIN_DIFFER:
            failures.append(f"{source}: two copyTo reads agree (differ={differ})")

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print("PASS: VideoFrame.copyTo of canvas-sourced frames is protected like getImageData")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
