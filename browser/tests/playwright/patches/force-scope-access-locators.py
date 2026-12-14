"""
Verify `forceScopeAccess` lets Playwright locators pierce closed shadow roots (#1030).

`force-scope-access.py` covers `page.evaluate()`: with the flag set, the
default world is the system-principal master sandbox, so evaluated code can
read `Element.shadowRootUnl` (patches/shadow-root-bypass.patch). Locators do
not run there. Playwright's injected selector engine runs in a named utility
world, which FrameTree.js creates without the master sandbox, and it pierces
shadow roots through the spec `.shadowRoot` accessor -- which is null for a
closed root, so a locator inside one matched nothing even with the flag on.

FrameTree.js therefore installs a `shadowRoot` accessor on a named world's
`Element.prototype` (its Xray expando) when the flag is on: the getter returns
`shadowRootUnl`, falling back to the stock getter, and the setter forwards to
the stock setter. The named sandbox itself keeps the extended page
principal -- the utility world's injected code needs it (`set_content`'s
`document` writes throw "The operation is insecure" from a system sandbox) --
so the getter reaches `shadowRootUnl` by calling its native getter,
extracted in the master sandbox, directly from chrome code: `shadowRootUnl`'s
gate reads the subject principal of the realm the Xray traps enter, so a
waived property access from a page-principal sandbox presents the page
principal and the property stays undefined. The page's own prototypes and the
default world are untouched, so page script still cannot see the closed root
or the privileged property. This is a separate guard from
`force-scope-access.py` because the two behaviours run in different worlds
through different accessors; a failure in one says nothing about the other.

Run against a specific build:
    CAMOUFOX_EXECUTABLE_PATH=/path/to/camoufox-bin python browser/tests/playwright/patches/force-scope-access-locators.py
(without the env var it uses the camoufox-managed browser download.)
Against an unpackaged objdir build, run `make -C browser stage-fonts` first: these launch
through AsyncCamoufox, which sets FONTCONFIG_FILE, and a build with no bundled
fonts fails startup in a way that surfaces as a confusing TargetClosedError.

What PASS means:
    * with forceScopeAccess=True, `page.locator('#secret')` finds the element
      inside the closed root, its text is readable, and it has a bounding box;
    * the chained `page.locator('#host').locator('#secret')` form from the
      issue finds it too;
    * with the flag off, the locator finds nothing;
    * in both modes page script sees `.shadowRoot === null` for the closed
      root and no `shadowRootUnl`, and under the flag `evaluate()`'s spec
      `.shadowRoot` still stays null (the accessor is not in the default
      world).
"""

import asyncio
import sys
import time
from typing import Any, Dict

from camoucat.async_api import AsyncCamoucat as AsyncCamoufox
from helpers import launch_kwargs

PAGE = """
<div id="host"></div>
<script>
  const host = document.querySelector('#host');
  const root = host.attachShadow({mode: 'closed'});
  root.innerHTML = '<span id="secret">inside</span>';
  // What the page itself can detect.
  const data = document.documentElement.dataset;
  data.specShadowRoot = host.shadowRoot === null ? 'null' : typeof host.shadowRoot;
  data.shadowUnlOnElement = typeof host.shadowRootUnl;
  data.shadowUnlOnPrototype = ('shadowRootUnl' in Element.prototype) ? 'present' : 'absent';
</script>
"""

# A slow runner may take a while to bring up the utility world on the first
# locator query; poll to a deadline instead of sleeping a fixed time.
COUNT_WITHIN_S = 10


def _check(results: Dict[str, Any], label: str, got: Any, expected: Any) -> None:
    ok = got == expected
    results[label] = ok
    verdict = "PASS" if ok else "FAIL"
    suffix = "" if ok else f" (expected {expected!r})"
    print(f"  {verdict} {label:44} -> {got!r}{suffix}")


async def _poll_count(locator: Any, want_found: bool) -> int:
    count = await locator.count()
    if not want_found:
        return count
    deadline = time.monotonic() + COUNT_WITHIN_S
    while count < 1 and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
        count = await locator.count()
    return count


async def _run(force_scope_access: bool) -> bool:
    results: Dict[str, Any] = {}
    print(f"\n=== forceScopeAccess={force_scope_access} ===")
    # Not a documented Camoufox() kwarg; pass it straight through as config.
    config = {"forceScopeAccess": True} if force_scope_access else None
    async with AsyncCamoufox(**launch_kwargs(os="linux", config=config)) as browser:
        page = await browser.new_page()
        await page.set_content(PAGE)

        secret = page.locator("#secret")
        count = await _poll_count(secret, want_found=force_scope_access)
        _check(
            results,
            "locator finds the closed-root element",
            count >= 1 if force_scope_access else count,
            True if force_scope_access else 0,
        )

        chained = await _poll_count(
            page.locator("#host").locator("#secret"),
            want_found=force_scope_access,
        )
        _check(
            results,
            "chained locator finds it through the host",
            chained >= 1 if force_scope_access else chained,
            True if force_scope_access else 0,
        )

        if force_scope_access and count >= 1:
            _check(
                results,
                "locator text is readable",
                await secret.text_content(),
                "inside",
            )
            box = await secret.bounding_box()
            _check(
                results,
                "locator has a bounding box",
                bool(box and box["width"] > 0 and box["height"] > 0),
                True,
            )
        elif force_scope_access:
            # Record the failure instead of letting text_content() /
            # bounding_box() wait out their timeouts and abort the guard.
            _check(results, "locator text is readable", None, "inside")
            _check(results, "locator has a bounding box", False, True)

        # --- the page must learn nothing, either way ---
        _check(results, "page spec .shadowRoot stays null", await page.get_attribute("html", "data-spec-shadow-root"), "null")
        _check(results, "page cannot see shadowRootUnl", await page.get_attribute("html", "data-shadow-unl-on-element"), "undefined")
        _check(
            results,
            "page prototype is untouched",
            await page.get_attribute("html", "data-shadow-unl-on-prototype"),
            "absent",
        )

        if force_scope_access:
            # The accessor belongs to named worlds only: the default world,
            # where evaluate() runs, keeps the spec accessor's refusal.
            _check(
                results,
                "evaluate spec .shadowRoot still null",
                await page.evaluate("document.querySelector('#host').shadowRoot"),
                None,
            )

    return all(results.values())


async def main() -> int:
    passed = True
    for force_scope_access in (False, True):
        if not await _run(force_scope_access):
            passed = False

    print()
    if passed:
        print("PASS: forceScopeAccess lets locators pierce closed shadow roots without leaking to the page")
    else:
        print("FAIL: locators cannot pierce closed shadow roots under forceScopeAccess, or the page can see the access")
    print()
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
