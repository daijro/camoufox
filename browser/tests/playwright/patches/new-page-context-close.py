r"""
A page still opening when its context closes fails alone; it does not wedge
every later page in the browser (#1175).

`Browser.newPage` serialised every page on `globalNewPageChain`
(additions/juggler/TargetRegistry.js), so one `_newPageInternal` that never
settled blocked `newPage` in all contexts, forever. Closing a context while
its page opens is such a call: `BrowserContext.destroy()` removes the
contextual identity before the new tab opens, `TabOpen` then throws
("cannot find context for userContextId=..."), no PageTarget is ever created,
and the waits for the window, the target and the timezone check never end
(microsoft/playwright#44628 -- in stock Playwright that hangs only the one
call, because upstream chains only until the first page, #34586).

`newPage` now chains only until the first page exists, as upstream does, and
`_newPageInternal` stops waiting when the context is destroyed: the half-opened
window is closed and that one page fails.

A context that already has a page waits, as it closes, for its pages to close.
One that opened just then was in nobody's list, and the close never answered.

The guard opens one page first, so the browser's first page exists, then on a
second context starts `new_page()` -- `Browser.newPage` -- and straight after
closes the context (`Browser.removeBrowserContext`), which is the protocol
race from #1175 (and the `storageState()`/`close()` race behind it). The
close must answer, a third context's `new_page()` must resolve promptly, and
the racing call must settle -- by failing -- instead of hanging. Every wait
is bounded, so a wedged chain fails here in about a minute, with the browser
closed, instead of at the runner's timeout.

    python browser/tests/playwright/patches/new-page-context-close.py
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

# Far past a blank page opening, far short of "never": an unbounded wait
# cannot satisfy any of these.
BOUNDED_S = 30


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat

    failures = []
    async with AsyncCamoucat(**launch_kwargs(humanize=False)) as browser:
        first = await browser.new_context()
        await asyncio.wait_for(first.new_page(), BOUNDED_S)

        racing = await browser.new_context()
        opening = asyncio.ensure_future(racing.new_page())
        # Straight after starting the page, with no wait in between: the two
        # protocol commands reach Juggler back to back, as in the report.
        try:
            await asyncio.wait_for(racing.close(), BOUNDED_S)
        except asyncio.TimeoutError:
            failures.append(
                f"closing the racing context did not answer within {BOUNDED_S}s")

        # Only the close is checked: Playwright never settles a page that closed
        # between Browser.newPage's answer and Page.ready.
        for delay in (0, 0.005, 0.01, 0.015, 0.02, 0.03):
            populated = await browser.new_context()
            try:
                await asyncio.wait_for(populated.new_page(), BOUNDED_S)
            except asyncio.TimeoutError:
                failures.append(f"new_page in a fresh context did not resolve within {BOUNDED_S}s; "
                                "one stuck page wedged newPage browser-wide")
                break
            late = asyncio.ensure_future(populated.new_page())
            await asyncio.sleep(delay)
            try:
                await asyncio.wait_for(populated.close(), BOUNDED_S)
            except asyncio.TimeoutError:
                failures.append(f"closing a context with a page did not answer within {BOUNDED_S}s "
                                f"when another page opened {delay * 1000:.0f} ms before")
                break
            finally:
                late.cancel()
                await asyncio.gather(late, return_exceptions=True)

        other = await browser.new_context()
        try:
            page = await asyncio.wait_for(other.new_page(), BOUNDED_S)
        except asyncio.TimeoutError:
            page = None
            failures.append(
                f"new_page in another context did not resolve within {BOUNDED_S}s; "
                "one stuck page wedged newPage browser-wide")
        if page is not None:
            try:
                answer = await asyncio.wait_for(page.evaluate("1 + 1"), BOUNDED_S)
            except asyncio.TimeoutError:
                failures.append(
                    f"the other context's page did not answer within {BOUNDED_S}s")
            else:
                print(f"  another context's page opened and answered {answer}")
                if answer != 2:
                    failures.append(f"the other context's page answered {answer}, not 2")

        deadline = time.monotonic() + BOUNDED_S
        while not opening.done() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if opening.done():
            error = opening.exception()
            if error:
                print(f"  the racing new_page failed: {str(error).splitlines()[0]}")
            else:
                failures.append("the new_page whose context was closed returned a page")
        else:
            failures.append(
                f"the new_page whose context was removed never settled within {BOUNDED_S}s")
            opening.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(opening, return_exceptions=True), 5)
            except asyncio.TimeoutError:
                pass

    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: a page whose context closes while it opens fails alone, and later pages open")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
