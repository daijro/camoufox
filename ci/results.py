"""The evidence bundle: the only thing allowed to decide whether a run is green.

camoucore's browser-ci holds it (camou_browser_ci.results, at
ci/browser-ci-ref); `from ci import results` is that module.
"""

import sys

from ._util import BROWSER  # noqa: F401 -- registers this browser first
from camou_browser_ci import results as _shared

sys.modules[__name__] = _shared
