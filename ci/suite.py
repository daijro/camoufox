"""Materialise the Playwright suite this run tests against.

camoucore's browser-ci holds it (camou_browser_ci.suite, at ci/browser-ci-ref);
this is its entry point here, so `python3 -m ci.suite` and
`from ci import suite` are that module.
"""

import sys

from ._util import BROWSER  # noqa: F401 -- registers this browser first
from camou_browser_ci import suite as _shared

if __name__ == "__main__":
    sys.exit(_shared.main())
sys.modules[__name__] = _shared
