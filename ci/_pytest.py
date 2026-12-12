"""Pytest plumbing for the suite runners.

Where the built binary is, which is Camoufox's own; running pytest and reading
its JUnit XML back are camoucore's browser-ci (camou_browser_ci.junit, at
ci/browser-ci-ref), re-exported here.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Optional

from ._util import BROWSER_ROOT, read_upstream_sh
from camou_browser_ci.junit import junit_test_id, parse_junit, run_pytest  # noqa: F401


def source_dir(version: Optional[str] = None, release: Optional[str] = None) -> Path:
    """The generated Firefox tree, e.g. browser/camoufox-153.0.4-beta.32/."""
    up = read_upstream_sh()
    return BROWSER_ROOT / f"camoufox-{version or up['version']}-{release or up['release']}"


def built_binary(version: Optional[str] = None, release: Optional[str] = None) -> Path:
    """Path to the freshly built camoufox-bin. Not guaranteed to exist."""
    override = os.environ.get("CAMOUFOX_BINARY")
    if override:
        return Path(override)
    return source_dir(version, release) / "obj-x86_64-pc-linux-gnu" / "dist" / "bin" / "camoufox-bin"


def require_binary(version: Optional[str] = None, release: Optional[str] = None) -> Path:
    path = built_binary(version, release)
    if not path.exists():
        raise FileNotFoundError(
            f"no built binary at {path}. Run `make -C browser build` first, or set CAMOUFOX_BINARY."
        )
    return path


def parse_junit_skip_reasons(path: Path) -> Dict[str, str]:
    """junit XML -> {skipped test id: the reason it skipped}.

    camoucore's parse_junit reports only the outcome, but this repository's
    native gate decides whether a skip is allowed by its reason: a runner
    without Xvfb must fail instead of reading as green. pytest writes that
    reason as the `<skipped>` element's message. Outcomes still come from
    parse_junit, so a test that skipped and then passed is a pass here too.
    """
    if not path.exists():
        return {}
    skipped_ids = {tid for tid, outcome in parse_junit(path).items() if outcome == "skip"}
    reasons: Dict[str, str] = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        skipped = case.find("skipped")
        if skipped is None:
            continue
        tid = junit_test_id(case.get("classname", ""), case.get("name", ""))
        if tid in skipped_ids:
            reasons[tid] = (skipped.get("message") or "").strip()
    return reasons
