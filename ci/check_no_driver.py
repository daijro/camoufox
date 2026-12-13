"""Fail when driver (launcher) code comes back into this repository.

camoucore's browser-ci holds it (camou_browser_ci.check_no_driver, at ci/browser-ci-ref);
this is its entry point here, so `python3 -m ci.check_no_driver` and
`from ci import check_no_driver` are that module.
"""

import sys

from ._util import BROWSER  # noqa: F401 -- registers this browser first
from camou_browser_ci import check_no_driver as _shared

if __name__ == "__main__":
    sys.exit(_shared.main())
sys.modules[__name__] = _shared
