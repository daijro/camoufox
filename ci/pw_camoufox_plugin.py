"""pytest plugin that lets upstream's own Playwright suite drive a Camoufox build.

Loaded with `-p` against an *unmodified* checkout of playwright-python's tests,
so upstream can refactor its conftest freely without breaking us. Four jobs:

1. **Point every launch at the build under test.** Upstream's `launch_arguments`
   fixture has no way to select a binary, so launches are intercepted at the
   implementation layer instead. Hooking `_impl` rather than the fixture is what
   makes this survive upstream reshuffling its fixtures. If no binary is given
   the plugin refuses to start, because the alternative is silently testing a
   downloaded stock Firefox and reporting a meaningless pass.

2. **Choose which world `evaluate()` runs in.** `CI_WORLD` selects it:
   `isolated` (the default, and what users get) or `main`.

   Camoufox evaluates in an isolated world -- the reason the fork exists.
   Upstream's suite asserts upstream semantics: tests read globals their own
   page scripts defined and pass handles into `evaluate()`, so a number of them
   fail on "X is not defined" for a global the page really did set. That is a
   known and deliberate divergence, not a regression.

   The suite therefore runs **isolated first**, which is the configuration users
   actually ship, and `ci/run_playwright.py` re-runs only what failed with
   `CI_WORLD=main` -- counting, naming and publishing every test that needed the
   fallback. A test that passes either way is conformant; the size of the
   fallback set is the isolated-world conformance gap, and watching it move is
   the point of measuring it this way round.

   Camoufox's own isolated-world behaviour keeps separate coverage in
   `browser/tests/playwright/patches/isolated-evaluate.py`, which must go on passing regardless --
   that is the file to check if isolation itself regresses, not this suite.

3. **Apply `ci/skiplist.yml`.** Deselects, rather than xfails, the tests Camoufox
   cannot pass by design. Deselection keeps them out of the totals entirely, so
   the pass rate means something.

4. **Shard.** `CI_SHARD=i/n` keeps a deterministic slice, so a 1500-test suite
   spreads across parallel runners. Sharding by a hash of the node id rather
   than by position means a shard's contents do not shift when upstream adds a
   test in the middle of a file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

_EXECUTABLE_ENV = "CAMOUFOX_EXECUTABLE_PATH"
_SHARD_ENV = "CI_SHARD"
_WORLD_ENV = "CI_WORLD"

MAIN_WORLD = "main"
ISOLATED_WORLD = "isolated"


# ---------------------------------------------------------------------------
# skiplist and shards: camoucore's browser-ci (camou_browser_ci.skiplist), on
# the path here because ci/_pytest.run_pytest puts it there, or beside this
# file in a checkout ci.suite prepared, for a re-run by hand.
# ---------------------------------------------------------------------------

from camou_browser_ci.skiplist import parse_shard, shard_of, skip_reason  # noqa: E402
from camou_browser_ci.skiplist import load_skiplist as _load_skiplist  # noqa: E402
from camou_browser_ci.skiplist import skiplist_path as _skiplist_path  # noqa: E402


def skiplist_path(path: Optional[Path] = None) -> Path:
    """Where the skiplist is read from: $CI_SKIPLIST, else next to this file."""
    return _skiplist_path(path, default=Path(__file__).resolve().parent / "skiplist.yml")


def load_skiplist(path: Optional[Path] = None) -> List[Dict[str, str]]:
    return _load_skiplist(skiplist_path(path), label="camoufox")


# ---------------------------------------------------------------------------
# browser wiring
# ---------------------------------------------------------------------------


def selected_world() -> str:
    """Which world this process evaluates in. Isolated unless asked otherwise.

    Defaulting to isolated means the plain `pytest -p pw_camoufox_plugin`
    someone runs by hand measures the browser as it actually ships, rather than
    a mode only the conformance suite uses.
    """
    return MAIN_WORLD if os.environ.get(_WORLD_ENV, "").strip().lower() == MAIN_WORLD else ISOLATED_WORLD


def _apply_world(world: str) -> None:
    """Set (or clear) `disableWorldIsolation` in CAMOU_CONFIG for this process.

    Clearing matters as much as setting: the fallback pass and the isolated pass
    are separate pytest processes but may inherit the same CAMOU_CONFIG from the
    job environment, and a stale `disableWorldIsolation: true` would make an
    "isolated" run quietly measure the main world -- which is precisely the
    reading this whole arrangement exists to produce.
    """
    raw = os.environ.get("CAMOU_CONFIG")
    config = json.loads(raw) if raw else {}
    if world == MAIN_WORLD:
        config["disableWorldIsolation"] = True
    else:
        config.pop("disableWorldIsolation", None)
    os.environ["CAMOU_CONFIG"] = json.dumps(config)


def _install_executable_path(path: str) -> None:
    from playwright._impl._browser_type import BrowserType

    for name in ("launch", "launch_persistent_context"):
        original = getattr(BrowserType, name, None)
        if original is None or getattr(original, "_camoufox_wrapped", False):
            continue

        def make(original: Any):  # noqa: ANN401
            async def wrapper(self, *args: Any, **kwargs: Any):  # noqa: ANN401
                # playwright's _impl uses camelCase; accept either spelling so a
                # rename upstream degrades to "we set it twice", not "we set
                # nothing". A test that supplies its own path keeps it.
                if not kwargs.get("executablePath") and not kwargs.get("executable_path"):
                    kwargs["executablePath"] = path
                return await original(self, *args, **kwargs)

            wrapper._camoufox_wrapped = True  # type: ignore[attr-defined]
            return wrapper

        setattr(BrowserType, name, make(original))


# ---------------------------------------------------------------------------
# hooks
# ---------------------------------------------------------------------------


def pytest_configure(config) -> None:  # noqa: ANN001
    config._camoufox_world = selected_world()
    _apply_world(config._camoufox_world)
    executable = os.environ.get(_EXECUTABLE_ENV)
    if not executable:
        raise RuntimeError(
            f"{_EXECUTABLE_ENV} is not set. The upstream conformance suite has no way to "
            "select a browser binary, so without it pytest would silently test a "
            "downloaded stock Firefox and report a meaningless pass."
        )
    _install_executable_path(os.path.abspath(executable))
    config._camoufox_skiplist = load_skiplist()
    # Report the file we actually read, not where this plugin happens to sit.
    # ci/suite.py copies the plugin into the fetched checkout, so those two are
    # different directories and the header used to name a path with no file at
    # the end of it -- which is worse than saying nothing when a skip is being
    # chased down.
    config._camoufox_skiplist_path = skiplist_path()
    config._camoufox_shard = parse_shard(os.environ.get(_SHARD_ENV))
    config._camoufox_skipped: Dict[str, str] = {}


def pytest_collection_modifyitems(config, items) -> None:  # noqa: ANN001
    entries = getattr(config, "_camoufox_skiplist", [])
    shard = getattr(config, "_camoufox_shard", None)
    skipped: Dict[str, str] = getattr(config, "_camoufox_skipped", {})

    keep = []
    deselected = []
    for item in items:
        reason = skip_reason(item.nodeid, entries)
        if reason:
            skipped[item.nodeid] = reason
            deselected.append(item)
            continue
        if shard and shard_of(item.nodeid, shard[1]) != shard[0]:
            deselected.append(item)
            continue
        keep.append(item)

    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = keep


def pytest_report_header(config) -> List[str]:  # noqa: ANN001
    shard = getattr(config, "_camoufox_shard", None)
    world = getattr(config, "_camoufox_world", ISOLATED_WORLD)
    lines = [
        f"camoufox: binary={os.environ.get(_EXECUTABLE_ENV)}",
        f"camoufox: evaluating in the {world} world"
        + (
            " -- this is the main-world FALLBACK pass; a test passing here failed "
            "under isolation"
            if world == MAIN_WORLD
            else " (as shipped). Failures are re-run in the main world and counted "
            "as fallbacks, not hidden."
        ),
        f"camoufox: {len(getattr(config, '_camoufox_skiplist', []))} skiplist entries "
        f"from {getattr(config, '_camoufox_skiplist_path', '(not loaded)')}",
    ]
    if shard:
        lines.append(f"camoufox: shard {shard[0]} of {shard[1]}")
    return lines


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:  # noqa: ANN001
    """Say what was skipped and why, so the list stays visible rather than silent."""
    skipped: Dict[str, str] = getattr(config, "_camoufox_skipped", {})
    if not skipped:
        return
    by_reason: Dict[str, int] = {}
    for reason in skipped.values():
        by_reason[reason] = by_reason.get(reason, 0) + 1
    terminalreporter.write_sep("-", f"camoufox skiplist: {len(skipped)} test(s) deselected")
    for reason, count in sorted(by_reason.items(), key=lambda kv: -kv[1]):
        terminalreporter.write_line(f"  {count:>4}  {' '.join(reason.split())[:150]}")
