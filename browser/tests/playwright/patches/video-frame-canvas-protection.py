"""
VideoFrame.copyTo of a canvas-sourced frame is protected at readback;
the frame's own pixels stay real.

With canvas protection on (the launchers' cross-OS canvas cover, forced
here with canvas_noise=True), getImageData returns placeholder data. A
VideoFrame built from the same canvas used to hand back the exact drawn
pixels from copyTo, so the two readbacks disagreed about one image.

webcodecs-canvas-protection.patch marks frames and ImageBitmaps that came
from a canvas and applies the getImageData extraction decision only at
copyTo. The frame's pixels are left alone: encoding or drawing it uses
the real pixels, a clone still carries the mark, a frame transferred to a
worker is still protected there, and a photo that never touched a canvas
reads back unchanged.

Cases:
  protected   copyTo of a canvas, OffscreenCanvas, canvas-backed
              ImageBitmap and a clone differs from the drawn pattern and
              between two reads, like getImageData.
  worker      a VideoFrame transferred with a real transfer list, and a
              canvas-made ImageBitmap transferred and turned into a
              frame inside the worker, both read back protected there.
  photo       a VideoFrame from a committed PNG's known pixels, decoded
              through Image() and never drawn to a canvas, reads back
              exactly and stably.
  drawback    drawing a protected frame via createImageBitmap onto a
              fresh canvas reads back protected, randomly per read.
  encoded     encoding a protected frame uses its real pixels: a VP8
              round trip read back from the decoded (unmarked) frame is
              close to the source colour, not placeholder noise.

    python browser/tests/playwright/patches/video-frame-canvas-protection.py
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

# 64x64 canvas: 12288 colour channels, 16384 bytes. Placeholder data is
# random, so about 255/256 of channels differ from the drawn pattern and
# two reads differ in almost every byte. Half is a wide margin that
# unprotected (exact) readback, at zero, cannot reach.
SIZE = 64
CHANNELS = SIZE * SIZE * 3
BYTES = SIZE * SIZE * 4
MIN_WRONG = CHANNELS // 2
MIN_DIFFER = BYTES // 2

# 16x16 PNG, four solid quadrants, generated once and committed here so
# the photo never passes through a protected canvas readback: toDataURL
# and draw-then-getImageData are both covered by canvas_noise.
PHOTO_W = PHOTO_H = 16
PHOTO_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAIUlEQVR42mMQVErBik7gQAyjGmij4VIKVnQCBxrVQBMNAI7+SpDoNJlEAAAAAElFTkSuQmCC"
)
# A flat colour survives lossy VP8 with only a small channel error;
# placeholder noise misses almost every channel. 48/255 and a tenth of
# the channels leave a wide margin between the two.
ENCODE_TOL = 48
ENCODE_MAX_WRONG = CHANNELS // 10
# PNG pixels are exact; a small tolerance absorbs decoder rounding only.
PHOTO_TOL = 4

PROBE = """<body><script>
(async () => {
  const W = 64, H = 64;
  const drawn = (x, y) => [(x * 37 + y * 11) % 256, (x * 5 + y * 91) % 256, (x * 13 + y * 7) % 256];
  const photo = (x, y) => [x < 8 ? 17 : 200, y < 8 ? 34 : 210, 100];
  const solid = () => [200, 100, 50];

  const fill = (ctx) => {
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
      const [r, g, b] = drawn(x, y);
      ctx.fillStyle = `rgb(${r},${g},${b})`;
      ctx.fillRect(x, y, 1, 1);
    }
  };
  // Channels more than tol away from the expected pixels. bg=true flips
  // red/blue for a copyTo BGRA readback; getImageData is RGBA.
  const wrong = (bytes, expect, w, h, bg, tol = 0) => {
    let n = 0;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const [r, g, b] = expect(x, y), o = (y * w + x) * 4;
      n += (Math.abs(bytes[o + (bg ? 2 : 0)] - r) > tol)
         + (Math.abs(bytes[o + 1] - g) > tol)
         + (Math.abs(bytes[o + (bg ? 0 : 2)] - b) > tol);
    }
    return n;
  };
  const differ = (a, b) => {
    let n = 0;
    for (let i = 0; i < a.length; i++) n += a[i] !== b[i];
    return n;
  };
  const copy = async (frame, w, h) => {
    const buf = new Uint8Array(w * h * 4);
    await frame.copyTo(buf, {format: 'BGRA'});
    frame.close();
    return buf;
  };
  const copyTwice = async (makeFrame, expect, w, h, tol = 0) => {
    const first = await copy(makeFrame(), w, h);
    const second = await copy(makeFrame(), w, h);
    return {wrong: wrong(first, expect, w, h, true, tol), differ: differ(first, second)};
  };

  const out = {};
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = W;
  const ctx = canvas.getContext('2d');
  fill(ctx);

  // Sanity: a launch without canvas_noise must fail loudly here.
  const image1 = ctx.getImageData(0, 0, W, H).data;
  const image2 = ctx.getImageData(0, 0, W, H).data;
  out.imageData = {wrong: wrong(image1, drawn, W, H, false), differ: differ(image1, image2)};

  out.canvas = await copyTwice(() => new VideoFrame(canvas, {timestamp: 0}), drawn, W, H);

  const offscreen = new OffscreenCanvas(W, H);
  fill(offscreen.getContext('2d'));
  out.offscreen = await copyTwice(() => new VideoFrame(offscreen, {timestamp: 0}), drawn, W, H);

  const bitmap = await createImageBitmap(canvas);
  out.bitmap = await copyTwice(() => new VideoFrame(bitmap, {timestamp: 0}), drawn, W, H);

  // clone() carries the canvas mark through VideoFrameData.
  out.clone = await copyTwice(() => {
    const frame = new VideoFrame(canvas, {timestamp: 0});
    const clone = frame.clone();
    frame.close();
    return clone;
  }, drawn, W, H);

  // Worker routes. The mark must survive both kinds of transfer:
  // (a) a VideoFrame handed over with a real transfer list;
  // (b) a canvas-made ImageBitmap transferred, with the frame built there.
  const workerCode = `
    onmessage = async (e) => {
      const {kind, source} = e.data;
      const frame = kind === 'frame' ? source : new VideoFrame(source, {timestamp: 0});
      const buf = new Uint8Array(${W} * ${H} * 4);
      await frame.copyTo(buf, {format: 'BGRA'});
      frame.close();
      postMessage(buf);
    };`;
  const workerFrame = new Worker(URL.createObjectURL(new Blob([workerCode])));
  const frameBuf = await new Promise((resolve) => {
    workerFrame.onmessage = (e) => resolve(e.data);
    const frame = new VideoFrame(canvas, {timestamp: 0});
    workerFrame.postMessage({kind: 'frame', source: frame}, [frame]);
  });
  workerFrame.terminate();
  out.workerFrame = {wrong: wrong(frameBuf, drawn, W, H, true)};

  const workerBitmap = new Worker(URL.createObjectURL(new Blob([workerCode])));
  const sentBitmap = await createImageBitmap(canvas);
  const bitmapBuf = await new Promise((resolve) => {
    workerBitmap.onmessage = (e) => resolve(e.data);
    workerBitmap.postMessage({kind: 'bitmap', source: sentBitmap}, [sentBitmap]);
  });
  workerBitmap.terminate();
  out.workerBitmap = {wrong: wrong(bitmapBuf, drawn, W, H, true)};

  // Ordinary photo: a committed PNG decoded straight into an <img>, never
  // through a canvas, so its known pixels read back exactly and stably.
  const img = new Image();
  img.src = 'data:image/png;base64,__PHOTO_PNG__';
  await img.decode();
  out.photo = await copyTwice(() => new VideoFrame(img, {timestamp: 0}), photo, __PHOTO_W__, __PHOTO_H__, __PHOTO_TOL__);

  // Drawing a protected frame back onto a fresh canvas still reads back
  // protected, and placeholder data is freshly random on every read.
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
    wrong: wrong(drawnBack1, drawn, W, H, false),
    differ: differ(drawnBack1, drawnBack2),
  };

  // Encoding uses the frame's own surface, not the protected copyTo read.
  // A flat source survives VP8; if construction had noised the frame, the
  // stream would carry noise and the decoded readback would be far from
  // the source colour. A decoded frame is not canvas-sourced, so its
  // copyTo is unprotected and shows what was actually encoded.
  const solidCanvas = document.createElement('canvas');
  solidCanvas.width = solidCanvas.height = W;
  const solidCtx = solidCanvas.getContext('2d');
  solidCtx.fillStyle = 'rgb(200,100,50)';
  solidCtx.fillRect(0, 0, W, H);
  const chunks = [];
  let encError = null, decError = null;
  const encoder = new VideoEncoder({
    output: (chunk) => chunks.push(chunk),
    error: (e) => { encError = String(e); },
  });
  encoder.configure({codec: 'vp8', width: W, height: H, bitrate: 4000000, framerate: 30});
  const encodeFrame = new VideoFrame(solidCanvas, {timestamp: 0});
  encoder.encode(encodeFrame, {keyFrame: true});
  await encoder.flush();
  encoder.close();
  encodeFrame.close();
  if (encError) throw new Error('VideoEncoder: ' + encError);
  const decoded = [];
  const decoder = new VideoDecoder({
    output: (frame) => decoded.push(frame),
    error: (e) => { decError = String(e); },
  });
  decoder.configure({codec: 'vp8', codedWidth: W, codedHeight: H});
  for (const chunk of chunks) decoder.decode(chunk);
  await decoder.flush();
  decoder.close();
  if (decError) throw new Error('VideoDecoder: ' + decError);
  if (!decoded.length) throw new Error('VideoDecoder produced no frame');
  const decodedBuf = await copy(decoded[0], W, H);
  for (const frame of decoded.slice(1)) frame.close();
  out.encoded = {wrong: wrong(decodedBuf, solid, W, H, true, __ENCODE_TOL__), frames: decoded.length};

  document.body.dataset.r = JSON.stringify(out);
})().catch(e => { document.body.dataset.r = JSON.stringify({error: String(e)}); });
</script></body>"""

# The probe is a plain string: only these tokens are Python-side. Everything
# else with ${...} is JavaScript interpolating its own W/H and rgb channels.
for _token, _value in (
    ("__PHOTO_PNG__", PHOTO_PNG),
    ("__PHOTO_W__", str(PHOTO_W)),
    ("__PHOTO_H__", str(PHOTO_H)),
    ("__PHOTO_TOL__", str(PHOTO_TOL)),
    ("__ENCODE_TOL__", str(ENCODE_TOL)),
):
    PROBE = PROBE.replace(_token, _value)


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
    for source in ("canvas", "offscreen", "bitmap", "clone"):
        wrong, differ = got[source]["wrong"], got[source]["differ"]
        print(f"{source}: copyTo wrong={wrong}/{CHANNELS}, two reads differ={differ}/{BYTES}")
        if wrong <= MIN_WRONG:
            failures.append(f"{source}: VideoFrame.copyTo returns the drawn pixels (wrong={wrong})")
        if sane and differ <= MIN_DIFFER:
            failures.append(f"{source}: two copyTo reads agree (differ={differ})")

    for source in ("workerFrame", "workerBitmap"):
        worker_wrong = got[source]["wrong"]
        print(f"{source}: copyTo wrong={worker_wrong}/{CHANNELS}")
        if worker_wrong <= MIN_WRONG:
            failures.append(f"{source}: transferred frame.copyTo returns the drawn pixels "
                            f"(wrong={worker_wrong})")

    photo = got["photo"]
    print(f"photo: copyTo wrong={photo['wrong']} (tol={PHOTO_TOL}), "
          f"two reads differ={photo['differ']}/{BYTES}")
    if photo["wrong"] != 0:
        failures.append(f"photo: VideoFrame.copyTo does not return the known pixels (wrong={photo['wrong']})")
    if photo["differ"] != 0:
        failures.append(f"photo: two copyTo reads differ (differ={photo['differ']})")

    drawback = got["drawback"]
    print(f"drawback: getImageData wrong={drawback['wrong']}/{CHANNELS}, "
          f"two reads differ={drawback['differ']}/{BYTES}")
    if drawback["wrong"] <= MIN_WRONG:
        failures.append(f"drawback: drawing a protected frame back exposes the drawn pixels "
                        f"(wrong={drawback['wrong']})")
    if sane and drawback["differ"] <= MIN_DIFFER:
        failures.append(f"drawback: drawn-back readbacks agree (differ={drawback['differ']})")

    encoded = got["encoded"]
    print(f"encoded: copyTo wrong={encoded['wrong']}/{CHANNELS} (tol={ENCODE_TOL}), "
          f"frames={encoded['frames']}")
    if encoded["wrong"] > ENCODE_MAX_WRONG:
        failures.append(f"encoded: an encoded protected frame reads back noise, not its real "
                        f"pixels (wrong={encoded['wrong']}/{CHANNELS})")

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print("PASS: only VideoFrame.copyTo readback is protected; frames keep their real pixels, "
          "workers and clones stay protected, photos pass through, drawing and encoding stay real")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
