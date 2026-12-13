"""Put camoucore's shared browser CI (camou_browser_ci) on sys.path.

The pipeline both browser repositories share lives once, in camoucore's
browser-ci/. This repository runs it at the camoucore commit
`ci/browser-ci-ref` names: the first import fetches that commit's browser-ci/
from GitHub into a per-user cache, and every later one reuses it. A commit is
immutable, so the cache never goes stale, and moving the ref is how a change
there reaches this repository, tested in its pull request.

Stdlib only, and no pip, so a bare runner can import ci/ with nothing
installed. To run against a camoucore checkout instead (a change to
browser-ci not yet committed), point $CAMOU_BROWSER_CI at its browser-ci/.

This file is camoucore's browser-ci/src/camou_browser_ci/bootstrap.py, byte for
byte, in every browser repository (ci/check_no_driver.py checks); change it
there.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path, PurePosixPath

REF_FILE = Path(__file__).resolve().parent / "browser-ci-ref"
SOURCE_ENV = "CAMOU_BROWSER_CI"
CACHE_ENV = "CAMOU_BROWSER_CI_CACHE"
TARBALL = "https://codeload.github.com/CamouBrowser/camoucore/tar.gz/{ref}"
PACKAGE = "camou_browser_ci"


def ref() -> str:
    """The camoucore commit this repository runs browser-ci from."""
    value = REF_FILE.read_text(encoding="utf-8").strip()
    # A full commit, never a branch: a branch would move under a run, and the
    # cache below would keep serving the first copy it saw.
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise RuntimeError(f"{REF_FILE} must hold a full camoucore commit sha, not {value!r}")
    return value


def cache_root() -> Path:
    override = os.environ.get(CACHE_ENV)
    if override:
        return Path(override)
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "camou-browser-ci"


def extract(data: bytes, dest: Path) -> None:
    """Write the tarball's browser-ci/src/ to `dest`, refusing anything else."""
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            parts = PurePosixPath(member.name).parts
            if len(parts) < 4 or parts[1:3] != ("browser-ci", "src"):
                continue
            rel = parts[3:]
            if any(p in ("", ".", "..") for p in rel) or not (member.isfile() or member.isdir()):
                raise RuntimeError(f"refusing {member.name} from the camoucore tarball")
            target = dest.joinpath(*rel)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            assert source is not None
            target.write_bytes(source.read())
    if not (dest / PACKAGE / "__init__.py").is_file():
        raise RuntimeError(f"the camoucore tarball has no browser-ci/src/{PACKAGE}/")


def fetch(commit: str) -> Path:
    """browser-ci/src at `commit`, from the cache or GitHub."""
    final = cache_root() / commit
    if (final / PACKAGE / "__init__.py").is_file():
        return final
    final.parent.mkdir(parents=True, exist_ok=True)
    url = TARBALL.format(ref=commit)
    print(f"fetching camoucore browser-ci at {commit}", file=sys.stderr, flush=True)
    with urllib.request.urlopen(url, timeout=120) as resp:  # noqa: S310 - a fixed GitHub URL
        data = resp.read()
    staging = Path(tempfile.mkdtemp(prefix=f".{commit}-", dir=final.parent))
    try:
        extract(data, staging)
        try:
            staging.rename(final)
        except OSError:
            # Another process got there first with the same commit's files.
            if not (final / PACKAGE / "__init__.py").is_file():
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return final


def load() -> Path:
    """Make `import camou_browser_ci` work; returns the directory it comes from."""
    override = os.environ.get(SOURCE_ENV, "").strip()
    if override:
        if os.environ.get("GITHUB_ACTIONS"):
            raise RuntimeError(f"${SOURCE_ENV} is for a local run; CI runs ci/browser-ci-ref")
        root = Path(override).expanduser().resolve() / "src"
    else:
        root = fetch(ref())
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return root
