"""Work out which browser this run tests, and which Playwright suite tests it.

camoucore's browser-ci holds it (camou_browser_ci.versions, at ci/browser-ci-ref);
this is its entry point here, so `python3 -m ci.versions` and
`from ci import versions` are that module.
"""

import sys

from ._util import BROWSER  # noqa: F401 -- registers this browser first
from camou_browser_ci import versions as _shared

if __name__ == "__main__":
    sys.exit(_shared.main())
sys.modules[__name__] = _shared
