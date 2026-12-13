#!/usr/bin/env python3
"""Check an installed release wrapper against camoucore's contract.

camoucore's browser-ci holds the check (camou_browser_ci.check_wrapper, at
ci/browser-ci-ref; its docstring lists what it checks). Run it with the Python
that has the wrapper installed, outside the repository root, or the root
camoucat/ shadows the installed one:

    <venv>/bin/python ci/check_wrapper.py [--launcher camoufox] [--pin-tag TAG] [--exact-camoucore] [--npm-dir DIR]

--launcher names the wrapper: `camoucat` (the default), or `camoufox`, its old
name, which `python3 -m ci.release alias` gives the same wrapper.

A script, not `-m ci.check_wrapper`: importing the ci package would put this
checkout on the path.
"""

import argparse
import sys

import _bootstrap

_bootstrap.load()

from camou_browser_ci.check_wrapper import main  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--launcher", choices=("camoucat", "camoufox"), default="camoucat")
    known, rest = ap.parse_known_args()
    sys.exit(main(rest, launcher=known.launcher))
