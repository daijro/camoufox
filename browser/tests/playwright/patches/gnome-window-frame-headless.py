r"""
A headless window that claims Linux has the frame GTK draws on a GNOME desktop.

GTK decorates Firefox's windows itself on GNOME: a shadow inside the window
rect, around the client area, and for a pop-up without a toolbar a titlebar
too. outerWidth/outerHeight and mozInnerScreenX/Y include it, so a page told a
headless window, which had none, from one on a desktop.
widget/headless (window-frame-headless.patch) claims the same frame.

FRAMES is what the chrome window of stock Firefox 159 reads on Ubuntu's GNOME
session (Wayland, Yaru, scale 1, 2026-12-13), in CSS px: top, right, bottom,
left. This reads them from a -headless launch the same way, for a Linux identity
and for a launch with no identity on a Linux host, and checks that a Windows
identity does not get them.

    python browser/tests/playwright/patches/gnome-window-frame-headless.py
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary  # noqa: E402

FRAMES = {
    "toolbar normal": [23, 26, 29, 26],
    "toolbar maximized": [0, 0, 0, 0],
    "toolbar fullscreen": [0, 0, 0, 0],
    "popup normal": [60, 26, 29, 26],
    "popup maximized": [37, 0, 0, 0],
    "popup fullscreen": [0, 0, 0, 0],
}
LINUX = {"navigator.platform": "Linux x86_64"}
WINDOWS = {"navigator.platform": "Win32"}

JS = """
const done = arguments[arguments.length - 1];
(async () => {
  const main = Services.wm.getMostRecentWindow("navigator:browser");
  await main.delayedStartupPromise;
  const until = async (what, test) => {
    for (let i = 0; i < 400; i++) {
      if (test()) return;
      await new Promise(r => main.setTimeout(r, 25));
    }
    throw new Error("timed out waiting for " + what);
  };
  const out = {};
  const frame = w => {
    const left = w.mozInnerScreenX - w.screenX, top = w.mozInnerScreenY - w.screenY;
    return [top, w.outerWidth - w.innerWidth - left, w.outerHeight - w.innerHeight - top, left];
  };
  // The frame once two reads a while apart agree: a size change arrives in steps.
  const settled = async w => {
    let last = null;
    for (let i = 0; i < 40; i++) {
      await new Promise(r => main.setTimeout(r, 150));
      const now = JSON.stringify([frame(w), w.outerWidth, w.outerHeight]);
      if (now === last) return frame(w);
      last = now;
    }
    throw new Error("the window never settled");
  };
  const states = async (w, label) => {
    if (w.windowState !== w.STATE_NORMAL) { w.restore(); await until("normal", () => w.windowState === w.STATE_NORMAL); }
    out[label + " normal"] = await settled(w);
    w.maximize(); await until("maximized", () => w.windowState === w.STATE_MAXIMIZED);
    out[label + " maximized"] = await settled(w);
    w.restore(); await until("restored", () => w.windowState === w.STATE_NORMAL);
    w.fullScreen = true; await until("fullscreen", () => w.windowState === w.STATE_FULLSCREEN);
    out[label + " fullscreen"] = await settled(w);
    w.fullScreen = false; await until("fullscreen exit", () => w.windowState === w.STATE_NORMAL);
  };
  await states(main, "toolbar");
  const started = new Promise(r => Services.obs.addObserver(function seen(w) {
    Services.obs.removeObserver(seen, "browser-delayed-startup-finished"); r(w);
  }, "browser-delayed-startup-finished"));
  main.openDialog("chrome://browser/content/browser.xhtml", "_blank",
    "chrome,dialog=no,resizable,titlebar,close,minimizable,location,scrollbars,status,width=500,height=400", "about:blank");
  await states(await started, "popup");
  done(out);
})().catch(e => done({error: String(e)}));
"""


# The first window, once it has the size the identity drew.
STARTUP = """
const done = arguments[arguments.length - 1];
const w = Services.wm.getMostRecentWindow("navigator:browser");
w.setTimeout(() => {
  const b = w.gBrowser.selectedBrowser.getBoundingClientRect();
  done({maximized: w.windowState === w.STATE_MAXIMIZED, outer: [w.outerWidth, w.outerHeight],
        sides: Math.round(w.outerWidth - b.width)});
}, 6000);
"""


def window(width: int, height: int) -> dict:
    return {**LINUX, "screen.width": 1920, "screen.height": 1080, "screen.availWidth": 1920,
            "screen.availHeight": 1080, "window.outerWidth": width, "window.outerHeight": height}


def frames(binary: Path, config: dict, script: str = JS) -> dict:
    port = free_port()
    profile = tempfile.mkdtemp(prefix="gnome-frame-")
    Path(profile, "user.js").write_text(f'user_pref("marionette.port", {port});\n'
                                        'user_pref("browser.shell.checkDefaultBrowser", false);\n')
    env = {k: v for k, v in marionette_env().items()
           if k not in ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "MOZ_HEADLESS") and not k.startswith("CAMOU_")}
    if config:
        env["CAMOU_CONFIG_1"] = json.dumps(config)
    proc = subprocess.Popen([str(binary), "-headless", "-no-remote", "-profile", profile, *marionette_args(),
                             "about:blank"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        m = Marionette(port)
        m.call("Marionette:SetContext", {"value": "chrome"})
        out = m.call("WebDriver:ExecuteAsyncScript", {"script": script, "args": []}).get("value")
        m.close()
        return out
    finally:
        proc.kill()
        proc.wait()
        shutil.rmtree(profile, ignore_errors=True)


def main() -> int:
    if sys.platform != "linux":
        print("SKIP: the GTK build's headless widget")
        return 0
    binary = resolve_binary()
    failures = []
    for name, config in (("a Linux identity", LINUX), ("no identity", {})):
        got = frames(binary, config)
        if "error" in got:
            failures.append(f"{name}: {got['error']}")
            continue
        for state, want in FRAMES.items():
            print(f"  {name}, {state}: {got[state]} (stock {want})")
            if got[state] != want:
                failures.append(f"{name}, {state}: {got[state]}, stock GNOME {want}")
    windows = frames(binary, WINDOWS)
    print(f"  a Windows identity: {windows}")
    if "error" in windows or windows["toolbar normal"] == FRAMES["toolbar normal"]:
        failures.append(f"a Windows identity: {windows}")
    # As wide as the screen, real Linux windows are maximized and have no shadow.
    for size, want in (((1920, 1043), {"maximized": True, "outer": [1920, 1080], "sides": 0}),
                       ((1600, 900), {"maximized": False, "outer": [1600, 900], "sides": 52})):
        got = frames(binary, window(*size), STARTUP)
        print(f"  a {size[0]}x{size[1]} window on a 1920x1080 screen: {got}")
        if got != want:
            failures.append(f"a {size[0]}x{size[1]} window on a 1920x1080 screen: {got}, expected {want}")
    # A page asked to be smaller than that window keeps its size.
    for asked, outer in (({"window.innerWidth": 1200, "window.innerHeight": 700}, [1252, 837]),
                         ({"window.innerHeight": 700}, [1920, 837])):
        got = frames(binary, {**window(1920, 1080), **asked}, STARTUP)
        print(f"  the same screen filled, with {asked}: {got}")
        want = {"maximized": False, "outer": outer, "sides": 52}
        if got != want:
            failures.append(f"a page of {asked} in a maximized window: {got}, expected {want}")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: a headless window has the frame GTK draws on GNOME")
    return 0


if __name__ == "__main__":
    sys.exit(main())
