"""Fail `main` when ci/driver-ref names a camoucore branch instead of a commit.

camoucore's browser-ci holds it (camou_browser_ci.pair, at ci/browser-ci-ref);
this is its entry point here. A pull request names the camoucore branch it is
paired with; `main` names a commit, because that branch is deleted when its
pull request merges (ci/README.md, "A paired change").

    python3 -m ci.check_driver_ref [--on-main]
"""

import sys

from ._util import REPO_ROOT
from camou_browser_ci import pair

if __name__ == "__main__":
    sys.exit(pair.check_driver_ref(REPO_ROOT))
