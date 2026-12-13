"""Fold every result file into one verdict and one readable table.

camoucore's browser-ci holds it (camou_browser_ci.summarize, at ci/browser-ci-ref);
this is its entry point here, so `python3 -m ci.summarize` and
`from ci import summarize` are that module.
"""

import sys

from ._util import BROWSER  # noqa: F401 -- registers this browser first
from camou_browser_ci import summarize as _shared

if __name__ == "__main__":
    sys.exit(_shared.main())
sys.modules[__name__] = _shared
