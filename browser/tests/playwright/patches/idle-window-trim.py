"""
Verify a window that stopped drawing frees its render targets
(idle-window-trim.patch), and that nothing is lost by it.

With software WebRender every window's render targets are the browser process's
own memory, and stock keeps them for as long as the window is open: 40 MB for
each on v159.0-beta.48, for contexts that only wait. The browser reports them
per process, so the check reads that and not the process's size.

    drawn     the windows hold render targets while they draw
    animated  they still do IDLE_S after, when one window never stopped drawing
    idle      none are left once every window has been still for the patch's 10 s
    redrawn   a trimmed window draws the same pixels as before

    python browser/tests/playwright/patches/idle-window-trim.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, launch_kwargs, marionette_args, marionette_env  # noqa: E402

WINDOWS = 3
IDLE_S = 15
DEADLINE_S = 60
RENDER_TARGETS = """
return new Promise(resolve => {
  let bytes = 0;
  Cc["@mozilla.org/memory-reporter-manager;1"].getService(Ci.nsIMemoryReporterManager)
    .getReports((process, path, kind, units, amount) => {
      if (path === "gfx/webrender/textures/render-targets") bytes += amount;
    }, null, () => resolve(bytes), null, false);
});
"""
# Rounded, clipped and blurred content, which WebRender draws through render targets.
PAGE = """data:text/html,<style>
body { margin: 0; background: linear-gradient(red, blue); height: 3000px }
div { width: 300px; height: 200px; margin: 20px; border-radius: 40px; overflow: hidden;
      background: white; box-shadow: 0 0 30px black; filter: blur(1px) }
@keyframes spin { to { transform: rotate(360deg) } }
.spin { animation: spin 2s linear infinite }
</style><div>one</div><div id=mover>two</div><div>three</div>"""


def main() -> int:
    from camoucat.addons import DefaultAddons
    from camoucat.sync_api import Camoucat

    port = free_port()
    failures = []
    with Camoucat(**launch_kwargs(
        os="linux", window=(1280, 800), i_know_what_im_doing=True, exclude_addons=[DefaultAddons.UBO],
        args=marionette_args(), env=marionette_env(),
        firefox_user_prefs={"marionette.port": port, "gfx.webrender.software": True},
    )) as browser:
        # Marionette starts a session only once there is a window.
        pages = [browser.new_page() for _ in range(WINDOWS)]
        session = Marionette(port)
        try:
            def held() -> float:
                return session.js(RENDER_TARGETS) / 2**20

            for page in pages:
                page.goto(PAGE)
            before = [page.screenshot() for page in pages]
            pages[0].evaluate("document.getElementById('mover').className = 'spin'")
            drawn = held()
            print(f"drawn: {drawn:.1f} MB of render targets in {WINDOWS} windows")
            if not drawn:
                failures.append("drawn: no render targets reported -- check is vacuous")

            until = time.monotonic() + IDLE_S
            while time.monotonic() < until:
                time.sleep(0.5)
            animated = held()
            print(f"animated: {animated:.1f} MB with one window animating")
            if not animated:
                failures.append("animated: a window that never stopped drawing lost its render targets")

            pages[0].evaluate("document.getElementById('mover').className = ''")
            deadline = time.monotonic() + DEADLINE_S
            while (idle := held()) and time.monotonic() < deadline:
                time.sleep(0.5)
            print(f"idle: {idle:.1f} MB once every window is still")
            if idle:
                failures.append(f"idle: {idle:.1f} MB of render targets still held after {DEADLINE_S}s")

            changed = [n for n, page in enumerate(pages) if page.screenshot() != before[n]]
            print(f"redrawn: {WINDOWS - len(changed)} of {WINDOWS} windows draw the same pixels")
            if changed:
                failures.append(f"redrawn: windows {changed} drew something else after the trim")
        finally:
            session.close()
    print()
    for failure in failures:
        print(f"FAIL: {failure}")
    if not failures:
        print("PASS: idle windows free their render targets and draw the same afterwards.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
