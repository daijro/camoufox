"""Which browser this pipeline is for, and the shared plumbing under its own name.

Registers Camoucat with camoucore's browser-ci (camou_browser_ci; see
ci/__init__.py), then is camou_browser_ci.util: paths, subprocess, JSON,
hashing, logging. What is Camoucat's own below is data and the three hooks the
shared stages call back into: where the built binary is, how the Playwright
suite's interpreter is completed, and how sundial is opened.
"""

from __future__ import annotations

import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from camou_browser_ci import BEST, FIREFOX, Browser, SuiteSetup, configure

REPO_ROOT = Path(__file__).resolve().parent.parent


def _require_binary(arg: Optional[Path]) -> Path:
    if arg:
        return Path(arg)
    from ._pytest import require_binary

    return require_binary()


def _copy_plugin(checkout: Path) -> None:
    # The plugin travels with the checkout so the suite can be re-run by hand,
    # and the shared skiplist code it imports with it.
    import camou_browser_ci

    shutil.copy2(REPO_ROOT / "ci" / "pw_camoucat_plugin.py", checkout / "pw_camoucat_plugin.py")
    package = Path(camou_browser_ci.__file__).parent
    shutil.rmtree(checkout / "camou_browser_ci", ignore_errors=True)
    shutil.copytree(package, checkout / "camou_browser_ci", ignore=shutil.ignore_patterns("__pycache__"))


@asynccontextmanager
async def _sundial_session(*, binary: Path, os_name: str, headless: bool, host: str, collect_url: str):
    from camoucat.async_api import AsyncCamoucat

    del collect_url
    # The report reaches the collector as a public page POSTing to loopback.
    # From Firefox 156 that request is held for a Local Network Access prompt
    # nobody can answer, so exempt sundial's own origin -- the permission state
    # the page can read stays stock ("prompt").
    async with AsyncCamoucat(
        executable_path=str(binary),
        headless=headless,
        os=os_name,
        firefox_user_prefs={"network.lna.skip-domains": host},
        i_know_what_im_doing=True,
    ) as browser:
        context = await browser.new_context()
        yield context
        await context.close()


BROWSER = configure(Browser(
    name="camoucat",
    title="Camoucat",
    engine=FIREFOX,
    repo_root=REPO_ROOT,
    code_roots=("browser", "ci", ".github", "packages/camoufox"),
    pypi_dir="packages/camoucat/pypi",
    npm_dir="packages/camoucat/npm",
    # A constant on purpose: inverting it still needs the private vector list.
    id_salt="camoufox-harness/v1",
    require_binary=_require_binary,
    # The Playwright runner re-runs what fails under world isolation in the
    # main world; a test that passes there is a fallback, not a failure.
    retried=BEST,
    suite=SuiteSetup(
        tests_dir=REPO_ROOT / "browser" / "tests" / "playwright" / "camoucat",
        requirements=("PyYAML>=6.0",),
        # Playwright refuses to start if its own browser registry is empty,
        # even when every launch is redirected at our binary.
        playwright_install=("firefox",),
        prepared_hook=_copy_plugin,
    ),
    sundial_session=_sundial_session,
    summary_order=(
        "native_rules", "patches_apply", "build", "patch_guards",
        "patch_guards_spoofing", "patch_guards_automation", "patch_guards_parity",
        "skiplist_audit", "native_browser", "build_tester", "playwright",
        "native_growth", "sundial",
    ),
    summary_footer=(
        "<sub>The Playwright suite is upstream playwright-python at the tag above, "
        "fetched fresh, with "
        "[`browser/tests/playwright/camoucat/`](browser/tests/playwright/camoucat) "
        "overlaid. It runs with "
        "world isolation on — the configuration Camoucat ships — and only the failures "
        "are re-run with it off; those count as passes and are reported above as "
        "main-world fallbacks, which is the size of the isolated-world gap. Tests "
        "Camoucat cannot pass by design are deselected via "
        "[`ci/skiplist.yml`](ci/skiplist.yml) — each with a stated reason. The stealth "
        "check reports a grade only; its per-vector detail is deliberately never "
        "published.</sub>"
    ),
))

from camou_browser_ci import util as _shared  # noqa: E402

sys.modules[__name__] = _shared
