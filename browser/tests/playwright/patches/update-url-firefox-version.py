"""
Verify an update request names the Firefox version this build is
(update-url-firefox-version.patch).

The Gecko Media Plugins (OpenH264, Widevine) are found through Mozilla's update
server, in a URL that carries the application's version. A build's own version
has a suffix the server does not know ("159.0-beta.48"): it answered 400, and
the browser stayed on the plugin versions compiled into it for as long as it
ran. Stock Firefox sends its version there, and gets the current plugins.

    differs  the build's version is not a plain Firefox version -- else the check is vacuous
    version  the plugin update URL carries the platform's version, digits and dots only

    python browser/tests/playwright/patches/update-url-firefox-version.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, launch_kwargs, marionette_args, marionette_env  # noqa: E402

FORMATTED = """
const { UpdateUtils } = ChromeUtils.importESModule("resource://gre/modules/UpdateUtils.sys.mjs");
return UpdateUtils.formatUpdateURL("%VERSION%").then(version => ({
  version,
  app: Services.appinfo.version,
  platform: Services.appinfo.platformVersion,
  url: Services.prefs.getStringPref("media.gmp-manager.url", ""),
}));
"""


def main() -> int:
    from camoucat.sync_api import Camoucat

    port = free_port()
    with Camoucat(**launch_kwargs(
        i_know_what_im_doing=True, args=marionette_args(), env=marionette_env(),
        firefox_user_prefs={"marionette.port": port},
    )) as browser:
        # Marionette starts a session only once there is a window.
        browser.new_page()
        session = Marionette(port)
        try:
            seen = session.js(FORMATTED)
        finally:
            session.close()

    print("update URL:", seen["url"])
    print(f"application version {seen['app']}, platform version {seen['platform']}, sent {seen['version']}")
    if "%VERSION%" not in seen["url"]:
        print("FAIL: differs: the plugin update URL carries no version -- check is vacuous")
        return 1
    if re.fullmatch(r"\d+(\.\d+)*", seen["app"]):
        print("FAIL: differs: this build's version is a plain Firefox version -- check is vacuous")
        return 1
    if seen["version"] != seen["platform"] or not re.fullmatch(r"\d+(\.\d+)*", seen["version"]):
        print(f"FAIL: version: the update request names {seen['version']!r}, which the update server refuses")
        return 1
    print("PASS: update requests name the Firefox version.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
