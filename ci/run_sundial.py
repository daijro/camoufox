"""The stealth gate: sundial's grade for the built browser, and nothing else.

camoucore's browser-ci holds it (camou_browser_ci.sundial, at ci/browser-ci-ref);
this is its entry point here, so `python3 -m ci.run_sundial` and
`from ci import run_sundial` are that module.
"""

import sys

from ._util import BROWSER  # noqa: F401 -- registers this browser first
from camou_browser_ci import sundial as _shared

if __name__ == "__main__":
    sys.exit(_shared.main())
sys.modules[__name__] = _shared
