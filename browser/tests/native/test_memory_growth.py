"""Does any one browser mechanism leak when driven hard?

Motivated by daijro/camoucat#762, where an ad-heavy page grows a content process
to ~15 GB while the parent stays flat. Reproducing that needs the real page and
a couple of minutes; what does not is the *shape* of it.

Method: drive one mechanism N times, then 4N times, and compare how much the
content process grew. A bounded implementation costs about the same either way,
because the peak is set by how much is alive at once. A per-iteration leak costs
about four times as much, because the cost is paid per iteration and never
returned. Measuring the slope rather than the total is what makes this work at
N=400 in seconds instead of needing the 15 GB.

Each mechanism is churned in isolation, so a failure names a culprit -- iframes,
canvas readback, WebGL contexts, workers, script compilation, font measurement --
rather than reporting that memory went up. Every page is served from loopback:
no network, no ad rotation, byte-identical every run.

The theory being tested is that Camoucat adds per-something state stock Firefox
has no equivalent of -- an isolated world per document, a noise seed per canvas,
a spoofed list per font family -- and that something churning fast enough
accumulates it.

Result at the time of writing: all six mechanisms passed at n=150 vs n=600
against v152.0.4-beta.30, so none of them leaks per iteration at that scale.

What that does NOT establish, and the reason this file is a detector rather than
an answer to #762:

  * a leak that only becomes visible past a few thousand iterations;
  * a leak in the *combination* -- #762's page runs all of these at once, and
    an isolated world per cross-origin iframe is not the same object as one per
    same-origin srcdoc frame;
  * anything that needs real ad content: cross-origin frames, live network,
    asm.js compilation at scale, video;
  * the runaway in #762 itself, which needs that page.

A pass here is evidence against a per-iteration leak in the mechanism tested. It
is not evidence that #762 is fixed, and this file should not be cited as such.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from _chaos import BROWSER, WEB_CONTENT, wait_for_process
from _churn import BODIES, ChurnServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "playwright" / "patches"))
from helpers import Marionette, free_port, marionette_args, marionette_env  # noqa: E402

pytestmark = pytest.mark.asyncio

# Small enough to stay quick, large enough that a per-iteration leak of even a
# few KB is visible above the noise.
BASE_N = 150
FACTOR = 4

# A leak scales with the count; bounded overhead does not. Requiring the 4x run
# to stay under 2.5x the base leaves room for allocator behaviour and JIT warmup
# while still failing a genuine per-iteration leak, which lands at ~4x.
MAX_SLOPE = 2.5

# Below this, the numbers are allocator noise and the ratio is meaningless.
NOISE_FLOOR_MB = 12.0

# Pages opened and closed for the parent's measurement, and the growth under
# which its ratio is noise: up to nine closed windows await the next minimize,
# a few MB each. A retained window per page passes this within ~40 pages.
PAGE_CYCLES = 40
PAGE_GROWTH_FLOOR_MB = 150.0


# After a forced collection, the content process has settled when its RSS moves less
# than SETTLED_MB across SETTLED_SAMPLES one-second samples.
SETTLED_MB = 2.0
SETTLED_SAMPLES = 5
SETTLE_DEADLINE_S = 60


async def _retained_rss(content, marionette) -> int:
    """The content process's RSS once its garbage is collected.

    Iframe documents are freed by a cycle collection that comes 10-20 s after the
    churn; measured before it, 600 iframes look like a 400 MB leak that settles
    to 37 MB. `child-mmu-request` is about:memory's "Minimize memory usage" for
    every content process. It reports no completion, so RSS is polled until it
    stops moving.
    """
    marionette.js('Services.obs.notifyObservers(null, "child-mmu-request"); return 0;')
    samples = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SETTLE_DEADLINE_S
    while loop.time() < deadline:
        samples.append(content.memory_info().rss)
        recent = samples[-SETTLED_SAMPLES:]
        if len(recent) == SETTLED_SAMPLES and (max(recent) - min(recent)) / 2**20 < SETTLED_MB:
            return recent[-1]
        await asyncio.sleep(1)
    pytest.fail(f"the content process's RSS did not settle within {SETTLE_DEADLINE_S} s of a "
                f"forced collection: {[round(r / 2**20) for r in samples[-SETTLED_SAMPLES:]]} MB")


async def _churn(binary, server, mechanism: str, n: int, os: str, psutil_mod) -> float:
    """Run one churn page and return the content process's retained growth, in MB."""
    from camoucat.async_api import AsyncCamoucat

    port = free_port()
    async with AsyncCamoucat(
        executable_path=str(binary), headless=True, os=os, args=marionette_args(),
        env=marionette_env(), firefox_user_prefs={"marionette.port": port},
        i_know_what_im_doing=True,
    ) as browser:
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto("about:blank")

        content = wait_for_process(psutil_mod, WEB_CONTENT, timeout=60)[0]
        baseline = content.memory_info().rss

        await page.goto(server.url(mechanism, n), wait_until="load", timeout=120_000)
        try:
            await page.wait_for_selector("html[data-done]", state="attached", timeout=180_000)
        except Exception:
            pytest.fail(f"the {mechanism} churn did not finish {n} iterations within 180 s")

        marionette = Marionette(port)
        try:
            retained = await _retained_rss(content, marionette)
        except psutil_mod.NoSuchProcess:
            pytest.fail(
                f"the content process died churning {mechanism} at n={n}. That is #762's "
                "symptom, reached without an ad in sight."
            )
        finally:
            marionette.close()
        await context.close()

    return (retained - baseline) / (1024 * 1024)


# Each identity OS, set rather than drawn: another OS's identity renders with that
# OS's bundled fonts and its own spoofed values, and #1198's runaway needed a
# macOS identity on a Linux host.
IDENTITY_OSES = ("linux", "macos", "windows")


@pytest.mark.parametrize("os", IDENTITY_OSES)
@pytest.mark.parametrize("mechanism", sorted(BODIES))
async def test_mechanism_does_not_leak_per_iteration(binary, psutil_mod, mechanism, os):
    """Growth must not scale with how many times the mechanism ran."""
    with ChurnServer() as server:
        small = await _churn(binary, server, mechanism, BASE_N, os, psutil_mod)
        large = await _churn(binary, server, mechanism, BASE_N * FACTOR, os, psutil_mod)

    if max(small, large) < NOISE_FLOOR_MB:
        pytest.skip(
            f"{mechanism}: growth stayed under the noise floor "
            f"({small:.1f} MB at n={BASE_N}, {large:.1f} MB at n={BASE_N * FACTOR}); "
            "nothing to measure a slope against"
        )

    slope = large / max(small, 1.0)
    assert slope <= MAX_SLOPE, (
        f"{mechanism} grows with iteration count: {small:.1f} MB at n={BASE_N} vs "
        f"{large:.1f} MB at n={BASE_N * FACTOR} ({slope:.1f}x for {FACTOR}x the work). "
        "Bounded overhead does not scale like that -- something is retained per "
        "iteration. This is the shape daijro/camoucat#762 reaches on a real page."
    )


@pytest.mark.parametrize("closing", ["contexts", "pages"])
async def test_the_parent_frees_closed_pages(binary, psutil_mod, closing):
    """daijro/camoufox#1129: a server driving context after context grew the
    parent to 4.9 GB.

    Every page has its own chrome window, kept after the page closes until a
    full GC lets the cycle collector free it; a parent busy serving a driver
    rarely runs one on its own. Retained windows cost a few MB each, so growth
    tracks the number of pages closed, whether each in its own context or all
    in one long-lived context; bounded growth does not.
    """
    from camoucat.async_api import AsyncCamoucat

    async def cycle(browser, shared, n: int) -> None:
        for _ in range(n):
            context = shared or await browser.new_context()
            page = await context.new_page()
            await page.goto("about:blank")
            await page.close()
            if not shared:
                await context.close()

    async with AsyncCamoucat(
        executable_path=str(binary), headless=True, i_know_what_im_doing=True
    ) as browser:
        shared = await browser.new_context() if closing == "pages" else None
        parent = wait_for_process(psutil_mod, BROWSER, timeout=60)[0]
        # The first pages pay one-off costs (caches, the first window's
        # scripts), which belong to neither measurement.
        await cycle(browser, shared, 10)
        baseline = parent.memory_info().rss
        await cycle(browser, shared, PAGE_CYCLES)
        small = (parent.memory_info().rss - baseline) / (1024 * 1024)
        await cycle(browser, shared, PAGE_CYCLES * (FACTOR - 1))
        large = (parent.memory_info().rss - baseline) / (1024 * 1024)

    assert large <= max(small * MAX_SLOPE, PAGE_GROWTH_FLOOR_MB), (
        f"the parent grows with every closed page ({closing} closed): {small:.0f} MB "
        f"after {PAGE_CYCLES} pages, {large:.0f} MB after {PAGE_CYCLES * FACTOR}. "
        "Closed pages' chrome windows are being retained (#1129)."
    )


async def test_the_parent_does_not_grow_while_a_content_process_churns(binary, psutil_mod):
    """#762 measured the parent flat at 479 MB while a child reached 15 GB.

    Containment is a property in its own right: if churn in one tab pushed the
    parent up, one bad page would degrade every other tab in the browser.
    """
    from camoucat.async_api import AsyncCamoucat

    with ChurnServer() as server:
        async with AsyncCamoucat(
            executable_path=str(binary), headless=True, i_know_what_im_doing=True
        ) as browser:
            context = await browser.new_context()
            page = await context.new_page()
            await page.goto("about:blank")

            parent = wait_for_process(psutil_mod, BROWSER, timeout=60)[0]
            baseline = parent.memory_info().rss

            for mechanism in ("iframe", "canvas", "script"):
                await page.goto(server.url(mechanism, BASE_N * 2), wait_until="load",
                                timeout=120_000)
                await asyncio.sleep(2)

            await asyncio.sleep(3)
            growth_mb = (parent.memory_info().rss - baseline) / (1024 * 1024)
            await context.close()

    assert growth_mb < 250, (
        f"the browser parent grew {growth_mb:.0f} MB while a content process did the "
        "churning. Work in one tab is meant to stay in that tab's process."
    )
