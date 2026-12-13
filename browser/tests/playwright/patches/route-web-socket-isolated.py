"""
Verify route_web_socket() fails loudly under world isolation (#775, interim).

Playwright implements WebSocket routing by replacing window.WebSocket from an
init script and exposing a '__pwWebSocketBinding' in the default world. Camoucat
runs that world as a sandbox the page cannot see (FrameTree.js), so the mock
landed where page script never looks: a socket the page itself opened was never
intercepted, the handler never fired, and the caller got no error. This guard
covers only the interim tier from #775 -- rejecting the installation with a
clear protocol error while isolation is on. Intercepting below the DOM object
so routing actually works under isolation remains future work, which is also
why the upstream route_web_socket tests stay in ISOLATION_HANGS
(ci/run_playwright.py): they assert working routing, not just a loud refusal.

Run against a specific build:
    CAMOUFOX_EXECUTABLE_PATH=/path/to/camoucat-bin python browser/tests/playwright/patches/route-web-socket-isolated.py
Against an unpackaged objdir build, run `make -C browser stage-fonts` first.

What PASS means:
    * with isolation on (the shipped default), page.route_web_socket() and
      context.route_web_socket() raise an error naming route_web_socket and
      world isolation, instead of reporting success;
    * ordinary automation still works on that same launch: expose_function
      registers and answers, and an ordinary add_init_script lands;
    * with isolation off ('disableWorldIsolation': true), both
      page.route_web_socket() and context.route_web_socket() register without
      any error -- the upstream main-world path is untouched, on both the Page
      and the Browser init-script handlers. The launch proves isolation really
      is off by reading a page global through evaluate(), which only the main
      world allows.
"""

import asyncio
import sys
from typing import Any, Dict, Optional

from camoucat.async_api import AsyncCamoucat
from helpers import launch_kwargs


async def _handler(ws: Any) -> None:
    await ws.close()


def _check(results: Dict[str, Any], label: str, got: Any, expected: Any) -> None:
    ok = got == expected and type(got) is type(expected)
    results[label] = ok
    verdict = "PASS" if ok else "FAIL"
    suffix = "" if ok else f" (expected {expected!r})"
    print(f"  {verdict} {label:46} -> {got!r}{suffix}")


async def _error_of(coro: Any) -> Optional[str]:
    try:
        await coro
    except Exception as exc:  # noqa: BLE001 - the message is the point
        return str(exc)
    return None


async def _run_isolated() -> bool:
    results: Dict[str, Any] = {}
    print("\n=== isolation on (shipped default) ===")
    async with AsyncCamoucat(**launch_kwargs(os="linux")) as browser:
        context = await browser.new_context()
        page = await context.new_page()
        await page.set_content("<!doctype html><title>probe</title>")

        message = await _error_of(page.route_web_socket("**/*", _handler))
        print(f"       page refusal: {message}")
        _check(
            results,
            "page.route_web_socket raises, naming isolation",
            message is not None
            and "route_web_socket" in message
            and "world isolation" in message,
            True,
        )

        message = await _error_of(context.route_web_socket("**/*", _handler))
        print(f"       context refusal: {message}")
        _check(
            results,
            "context.route_web_socket raises, naming isolation",
            message is not None
            and "route_web_socket" in message
            and "world isolation" in message,
            True,
        )

        print("  -- ordinary automation still works --")
        await page.expose_function("guardAddOne", lambda value: value + 1)
        _check(
            results,
            "expose_function registers and answers",
            await page.evaluate("globalThis.guardAddOne(41)"),
            42,
        )
        # A navigation, not set_content(): init scripts run on a new document,
        # and set_content() reuses the current one, so the script would never
        # run there. Context-level add_init_script + new page is also the
        # Browser.setInitScripts path that just refused the WebSocket route,
        # so this proves that path still accepts ordinary scripts afterwards.
        await context.add_init_script("window.__guardInit = 'present';")
        probe = await context.new_page()
        await probe.goto("about:blank")
        _check(
            results,
            "ordinary init script still lands",
            await probe.evaluate("window.__guardInit"),
            "present",
        )
    return all(results.values())


async def _run_main_world() -> bool:
    results: Dict[str, Any] = {}
    print("\n=== isolation off (disableWorldIsolation) ===")
    async with AsyncCamoucat(
        **launch_kwargs(
            os="linux",
            config={"disableWorldIsolation": True},
            i_know_what_im_doing=True,
        )
    ) as browser:
        context = await browser.new_context()
        page = await context.new_page()
        await page.set_content(
            "<!doctype html><script>window.pageSecret = 41;</script>"
        )
        _check(
            results,
            "isolation really is off (page global visible)",
            await page.evaluate("window.pageSecret"),
            41,
        )
        message = await _error_of(page.route_web_socket("**/*", _handler))
        print(f"       page registration error: {message}")
        _check(
            results,
            "page.route_web_socket registers without error",
            message is None,
            True,
        )
        message = await _error_of(context.route_web_socket("**/*", _handler))
        print(f"       context registration error: {message}")
        _check(
            results,
            "context.route_web_socket registers without error",
            message is None,
            True,
        )
    return all(results.values())


async def main() -> int:
    passed = True
    if not await _run_isolated():
        passed = False
    if not await _run_main_world():
        passed = False

    print()
    print(
        "PASS: route_web_socket fails loudly under isolation"
        if passed
        else "FAIL: route_web_socket isolation behaviour is broken"
    )
    print()
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
