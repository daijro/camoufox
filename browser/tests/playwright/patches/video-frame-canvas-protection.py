"""
VideoFrame copyTo of a canvas-sourced frame returns protected pixels;
the frame's own pixels are untouched.

With canvas protection on (the launchers' canvas placeholder for a
cross-OS identity, forced here with canvas_noise=True), getImageData
returns random placeholder data. A VideoFrame built from the same
canvas returned the exact drawn pixels from copyTo: neither
VideoFrame::CopyTo nor the constructors consulted
CanvasUtils::ImageExtractionResult, so a page could read the
unprotected canvas through WebCodecs and the two readbacks disagreed
about the same content.

webcodecs-canvas-protection.patch marks frames (and ImageBitmaps) that
came from a canvas and applies the getImageData extraction decision
only at copyTo readback. The frame's pixels are left alone, so drawing
or encoding a canvas-sourced frame uses the real pixels, and a photo
that never touched a canvas reads back unchanged.

Cases:
  protected   copyTo of a canvas, OffscreenCanvas and canvas-backed
              ImageBitmap frame differs from the drawn pattern and
              between two reads, like getImageData.
  worker      a canvas-sourced frame transferred to a worker still
              reads back protected there.
  photo       a VideoFrame built from a photo (an <img> decoded from a
              data URL, never drawn to a canvas) reads back the exact
              pixels, unchanged.
  drawback    drawing a protected frame (via ImageBitmap) onto a fresh
              canvas and reading that canvas back still shows protected
              data, consistent with the frame's copyTo: the protection
              is a property of the source, not of the copy.

    python browser/tests/playwright/patches/video-frame-canvas-protection.py
"""

import json
import os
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
    return {wrong: wrongBGRA(first), differ: differ(first, second), buf: first};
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
  const canvasFrame = await copyFrame(() => new VideoFrame(canvas, {timestamp: 0}));
  out.canvas = {wrong: canvasFrame.wrong, differ: canvasFrame.differ};

  const offscreen = new OffscreenCanvas(W, H);
  fill(offscreen.getContext('2d'));
  const offscreenFrame = await copyFrame(() => new VideoFrame(offscreen, {timestamp: 0}));
  out.offscreen = {wrong: offscreenFrame.wrong, differ: offscreenFrame.differ};

  const bitmap = await createImageBitmap(canvas);
  const bitmapFrame = await copyFrame(() => new VideoFrame(bitmap, {timestamp: 0}));
  out.bitmap = {wrong: bitmapFrame.wrong, differ: bitmapFrame.differ};
  bitmap.close();

  // Worker route: a canvas-sourced frame transferred to a worker must
  // still read back protected there, not raw.
  const workerCode = `
    onmessage = async (e) => {
      const frame = e.data;
      const buf = new Uint8Array(${64} * ${64} * 4);
      await frame.copyTo(buf, {format: 'BGRA'});
      frame.close();
      postMessage(buf);
    };`;
  const worker = new Worker(URL.createObjectURL(new Blob([workerCode])));
  const workerBuf = await new Promise((resolve) => {
    worker.onmessage = (e) => resolve(e.data);
    worker.postMessage(new VideoFrame(canvas, {timestamp: 0}), []);
  });
  worker.terminate();
  out.worker = {wrong: wrongBGRA(workerBuf)};

  // Photo route: a VideoFrame built from an <img> decoded from a data
  // URL (never drawn to a canvas) must read back the exact pixels.
  const photoCanvas = document.createElement('canvas');
  photoCanvas.width = photoCanvas.height = W;
  fill(photoCanvas.getContext('2d'));
  const img = new Image();
  img.src = photoCanvas.toDataURL('image/png');
  await img.decode();
  const photoFrame = await copyFrame(() => new VideoFrame(img, {timestamp: 0}));
  out.photo = {wrong: photoFrame.wrong, differ: photoFrame.differ};

  // Drawing a protected frame back onto a fresh canvas must still show
  // protected data, consistent with the frame's copyTo: the drawn copy
  // carries the mark, so its readback is protected too. Placeholder
  // data is freshly random on every read, so the check is that the
  // drawn-back readback is protected and differs between reads, not
  // that it byte-matches an earlier copyTo.
  const drawnBackCanvas = document.createElement('canvas');
  drawnBackCanvas.width = drawnBackCanvas.height = W;
  const drawnCtx = drawnBackCanvas.getContext('2d');
  const frameForBitmap = new VideoFrame(canvas, {timestamp: 0});
  const frameBitmap = await createImageBitmap(frameForBitmap);
  frameForBitmap.close();
  drawnCtx.drawImage(frameBitmap, 0, 0);
  frameBitmap.close();
  const drawnBack1 = drawnCtx.getImageData(0, 0, W, H).data;
  const drawnBack2 = drawnCtx.getImageData(0, 0, W, H).data;
  out.drawback = {
    wrong: wrongBGRA(drawnBack1),
    differ: differ(drawnBack1, drawnBack2),
  };

  document.body.dataset.r = JSON.stringify(out);
})().catch(e => { document.body.dataset.r = JSON.stringify({error: String(e)}); });
</script></body>"""


def main() -> int:
    from camoucat.sync_api import Camoucat

    with Camoucat(**launch_kwargs(os="windows", canvas_noise=True,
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

    # Worker route: the transferred frame must not leak raw pixels.
    worker_wrong = got["worker"]["wrong"]
    print(f"worker: copyTo wrong={worker_wrong}/{CHANNELS}")
    if worker_wrong <= MIN_WRONG:
        failures.append(f"worker: transferred VideoFrame.copyTo returns the drawn pixels (wrong={worker_wrong})")

    # Photo route: never drawn to a canvas, so readback is exact.
    photo = got["photo"]
    print(f"photo: copyTo wrong={photo['wrong']}/{CHANNELS}, two reads differ={photo['differ']}/{BYTES}")
    if photo["wrong"] != 0:
        failures.append(f"photo: VideoFrame.copyTo does not return the exact pixels (wrong={photo['wrong']})")
    if photo["differ"] != 0:
        failures.append(f"photo: two copyTo reads differ (differ={photo['differ']})")

    # Drawing back: still protected, and still random between reads.
    drawback = got["drawback"]
    print(f"drawback: getImageData wrong={drawback['wrong']}/{CHANNELS}, "
          f"two reads differ={drawback['differ']}/{BYTES}")
    if drawback["wrong"] <= MIN_WRONG:
        failures.append(f"drawback: drawing a protected frame back exposes the drawn pixels (wrong={drawback['wrong']})")
    if sane and drawback["differ"] <= MIN_DIFFER:
        failures.append(f"drawback: drawn-back readbacks agree (differ={drawback['differ']})")

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print("PASS: canvas-sourced VideoFrame.copyTo is protected at readback only; "
          "frames keep their pixels, photos pass through, workers and draw-backs stay protected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
