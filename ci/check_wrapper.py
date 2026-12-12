#!/usr/bin/env python3
"""Check an installed `camoufox` release wrapper against camoucore's contract.

camoucore's browser-ci holds the check (camou_browser_ci.check_wrapper, at
ci/browser-ci-ref; its docstring lists what it checks). Run it with the Python
that has the wrapper installed, outside the repository root, or the root
camoufox/ shadows the installed one:

    <venv>/bin/python ci/check_wrapper.py [--pin-tag TAG] [--exact-camoucore] [--npm-dir DIR]

A script, not `-m ci.check_wrapper`: importing the ci package would put this
checkout on the path.
"""

import sys

import _bootstrap

_bootstrap.load()

from camou_browser_ci.check_wrapper import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(launcher="camoufox"))
