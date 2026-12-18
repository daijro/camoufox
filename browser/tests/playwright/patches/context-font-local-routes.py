"""
Under a per-context font mask, measureText and @font-face local() must agree.

Both routes answer "is this family installed", and in a genuine Firefox they
resolve from the same font list, so they cannot disagree. The per-context
list (window.setFontList) filtered measureText through
FindAndAddFamiliesLocked, but the local() route in gfxUserFontSet only
consulted the global CAMOU_CONFIG allowlist, which a per-context launch does
not set: local() loaded the host's real families while measureText hid them
(daijro/camoufox#759).

local() is read four ways, since each finds its context on another path: alone
and after a url() that fails (which resumes on the main thread), in the page
and in a worker, which has no document.

The launch is raw (no global fonts allowlist), so only the per-context list
filters. Families that are locally loadable are discovered unmasked first;
a context then keeps one of them and the generics' families, so the
measureText baselines still resolve, and excludes the others.

What PASS means: every excluded family is hidden from every route, and a
kept family shows on all. Fewer than five locally loadable candidates, or
fewer than three excluded ones, fails instead of passing: the probe would
prove nothing about the routes.

    python browser/tests/playwright/patches/context-font-local-routes.py
"""

import asyncio
import json
import sys
from importlib.resources import files
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

LAUNCHER = files("camoucore.camoucat")

# Families a generic (monospace/serif) can resolve to on a stock host. They
# stay in the context's list so the baselines measure what they measured
# unmasked; they are not chosen as excluded targets or the kept control.
GENERIC_FAMILIES = {
    "DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono",
    "Liberation Sans", "Liberation Serif", "Liberation Mono",
    "Noto Sans", "Noto Serif", "Noto Sans Mono",
}

PROBE = """async (fonts) => {
  const ctx = document.createElement('canvas').getContext('2d');
  const text = 'mmmmmmmmmmlli1WQ@#';
  const width = font => { ctx.font = font; return ctx.measureText(text).width; };
  const bases = ['monospace', 'serif'].map(g => [g, width(`72px ${g}`)]);
  const byWidth = f => bases.some(([g, b]) => width(`72px "${f}", ${g}`) !== b);
  const out = [];
  const loads = async fonts => {
    const load = async source => {
      try { return (await new FontFace('probe', source).load()).status === 'loaded'; }
      catch (e) { return false; }
    };
    const out = [];
    for (const f of fonts)
      out.push([await load(`local("${f}")`),
                await load(`url("data:font/ttf;base64,AAAA"), local("${f}")`)]);
    return out;
  };
  const page = await loads(fonts);
  const source = `onmessage = async e => postMessage(await (${loads})(e.data))`;
  const worker = new Worker(URL.createObjectURL(new Blob([source])));
  const inWorker = await new Promise((resolve, reject) => {
    worker.onmessage = e => resolve(e.data);
    worker.onerror = e => reject(new Error('worker: ' + e.message));
    worker.postMessage(fonts);
  });
  worker.terminate();
  for (const [i, f] of fonts.entries())
    out.push({font: f, width: byWidth(f), local: page[i][0], 'local after url': page[i][1],
              'worker local': inWorker[i][0], 'worker local after url': inWorker[i][1]});
  return out;
}"""
ROUTES = ("width", "local", "local after url", "worker local", "worker local after url")


def candidates() -> list:
    lists = json.loads((LAUNCHER / "fonts.json").read_text())
    return sorted(set().union(*lists.values()) | GENERIC_FAMILIES)


async def main() -> int:
    from playwright.async_api import async_playwright

    binary = resolve_binary()
    print(f"Binary: {binary}")
    async with async_playwright() as p:
        browser = await p.firefox.launch(executable_path=str(binary), headless=True)
        try:
            page = await browser.new_page()
            await page.goto("about:blank")
            unmasked = await page.evaluate(PROBE, candidates())
            await page.close()

            # The probe is sound only for families both routes can see
            # unmasked, as in the issue's control row.
            loadable = [r["font"] for r in unmasked if all(r[route] for route in ROUTES)]
            print(f"  locally loadable families: {len(loadable)}")
            if len(loadable) < 5:
                print("FAIL: fewer than five candidate families load locally; "
                      "the two routes cannot be compared")
                return 1

            others = [f for f in loadable if f not in GENERIC_FAMILIES]
            targets = others[:-1][:7]
            if len(targets) < 3:
                print("FAIL: fewer than four candidate families besides the generics' own")
                return 1
            control = others[-1]
            # Only these: fontconfig substitutes an installed relative for a
            # missing family, as in stock, so a wider list can show a target's.
            allowed = sorted(GENERIC_FAMILIES | {control})
            print(f"  excluded by the context list: {len(targets)}; kept control: {control}")

            context = await browser.new_context()
            await context.add_init_script(
                f"if (typeof setFontList === 'function') "
                f"setFontList({json.dumps(','.join(allowed))});")
            page = await context.new_page()
            await page.goto("about:blank")
            masked = await page.evaluate(PROBE, targets + [control])
            await context.close()
        finally:
            await browser.close()

    failures = []
    for row in masked:
        want = row["font"] not in targets
        wrong = [route for route in ROUTES if row[route] != want]
        if wrong:
            failures.append(f"{row['font']}: {'kept' if want else 'excluded'} by the context list, "
                            f"but {'hidden from' if want else 'shown by'} {', '.join(wrong)}")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print(f"PASS: {len(targets)} excluded families are hidden from every route, "
          f"and {control} shows on all")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
