"""
Verify an extension's startup garbage is collected once it has started
(extension-startup-gc.patch).

uBlock Origin reads its filters from one large string at launch, and Firefox
collects the garbage that leaves only when uBO allocates again, almost a minute
later: until then its process held 480 MB on v159.0-beta.48, and 220 MB of it is
in use. The browser is left idle, because a page's requests run through uBO and
trigger a collection by themselves. Allocated heap is what is read, so memory
the host swapped out still counts.

    loaded     the extension process holds uBO's filters (over LOADED_MB)
    collected  and settles under LIMIT_MB before uBO's own save frees it

    python browser/tests/playwright/patches/extension-startup-gc.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, launch_kwargs, marionette_args, marionette_env  # noqa: E402

LOADED_MB = 100
LIMIT_MB = 300
# uBO saves its filters 53 s after it read them, and that save ends in a collection.
DEADLINE_S = 40
# Loading passes through the same range, but does not stay in it.
SETTLED_SAMPLES = 5
HEAP = """
return new Promise(resolve => {
  let bytes = 0;
  Cc["@mozilla.org/memory-reporter-manager;1"].getService(Ci.nsIMemoryReporterManager)
    .getReports((process, path, kind, units, amount) => {
      if (path === "heap-allocated" && /extension/i.test(process)) bytes += amount;
    }, null, () => resolve(bytes), null, false);
});
"""


def main() -> int:
    from camoucat.sync_api import Camoucat

    port = free_port()
    samples = []
    with Camoucat(**launch_kwargs(
        i_know_what_im_doing=True, args=marionette_args(), env=marionette_env(),
        firefox_user_prefs={"marionette.port": port},
    )) as browser:
        deadline = time.monotonic() + DEADLINE_S
        # Marionette starts a session only once there is a window.
        browser.new_page()
        session = Marionette(port)
        try:
            settled = 0
            while settled < SETTLED_SAMPLES and time.monotonic() < deadline:
                samples.append(session.js(HEAP) / 2**20)
                settled = settled + 1 if LOADED_MB <= samples[-1] <= LIMIT_MB else 0
                time.sleep(1)
        finally:
            session.close()

    print("extension process heap, MB:", " ".join(f"{mb:.0f}" for mb in samples))
    if max(samples) < LOADED_MB:
        print(f"FAIL: loaded: the extension process never held {LOADED_MB} MB -- check is vacuous")
        return 1
    if settled < SETTLED_SAMPLES:
        print(f"FAIL: collected: it still held {samples[-1]:.0f} MB after {DEADLINE_S}s (limit {LIMIT_MB} MB)")
        return 1
    print("PASS: the extension process collected its startup garbage.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
