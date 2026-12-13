#!/usr/bin/env python3
"""Real pages under each identity OS: does a content process run away?

The guards and the native suite drive pages someone wrote, so they catch what
someone thought of. #1198 came from one character in a captcha's UI: an
hCaptcha challenge shows ⚠️, and with a macOS identity on Linux that made the
tab map one font file 741 times and grow by about 800 MB, on every release for
months. This loads a few real pages under each identity OS and reports, for the
content processes, their peak RSS and the most times one file is mapped into
one of them. A file mapped hundreds of times is the shape of #1198 (one font
object per face of one file) whatever the file is, and it is far from the
dozens a healthy tab shows. The RSS limit catches a runaway of any other kind.

It needs the network, so no test gate runs it. The Real pages workflow
(.github/workflows/real-pages.yml) runs it daily against the newest browser
prerelease and opens an issue when a page breaches a limit; a maintainer
labels that `regression` to hold the train.

Linux only: it reads /proc/<pid>/maps.

    python3 -m ci.run_real_pages --binary path/to/camoucat-bin
"""

from __future__ import annotations

import argparse
import collections
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from ._util import log, set_output

IDENTITY_OSES = ("linux", "macos", "windows")

# Healthy tabs map one file a few dozen times at most (62 across a Linux
# identity's bundled fonts); #1198 mapped SFNS.ttf 741 times.
MAX_FILE_MAPPINGS = 200
MAX_RSS_MB = 4096
# How long each page is watched after its action: #1198's burst came within 3 s
# of the challenge opening.
WATCH_S = 20


def _click_hcaptcha_checkbox(page) -> None:
    page.frame_locator('iframe[src*="hcaptcha.com"][src*="frame=checkbox"]').locator("#checkbox").click(
        timeout=30_000)


@dataclass(frozen=True)
class Page:
    name: str
    url: str
    action: Optional[Callable] = None


PAGES = (
    # A challenge's UI, the source of #1198.
    Page("hcaptcha-challenge", "https://accounts.hcaptcha.com/demo", _click_hcaptcha_checkbox),
    # Language names in dozens of scripts, so font fallback on every OS's bundle.
    Page("wikipedia-portal", "https://www.wikipedia.org/"),
)


@dataclass
class Outcome:
    page: str
    os: str
    peak_rss_mb: int = 0
    max_mappings: int = 0
    most_mapped: str = ""
    error: str = ""

    @property
    def breached(self) -> bool:
        return not self.error and (self.max_mappings > MAX_FILE_MAPPINGS or self.peak_rss_mb > MAX_RSS_MB)


def _sample(psutil, outcome: Outcome) -> None:
    for proc in psutil.Process().children(recursive=True):
        try:
            cmdline = proc.cmdline()
            if "-contentproc" not in cmdline or "tab" not in cmdline:
                continue
            outcome.peak_rss_mb = max(outcome.peak_rss_mb, proc.memory_info().rss >> 20)
            with open(f"/proc/{proc.pid}/maps", encoding="utf-8", errors="replace") as maps:
                fields = [line.split(None, 5) for line in maps]
            # Files only: not shared-memory segments (/memfd:...) or devices.
            files = collections.Counter(f[5].strip() for f in fields if len(f) == 6 and f[5].startswith("/")
                                        and not f[5].startswith(("/memfd:", "/dev/")))
        except (psutil.Error, OSError):
            continue
        if files:
            path, count = files.most_common(1)[0]
            if count > outcome.max_mappings:
                outcome.max_mappings, outcome.most_mapped = count, Path(path).name


def visit(binary: Path, page: Page, os: str) -> Outcome:
    import psutil
    from camoucat.sync_api import Camoucat

    outcome = Outcome(page.name, os)
    try:
        with Camoucat(executable_path=str(binary), headless=True, os=os, i_know_what_im_doing=True) as browser:
            tab = browser.new_page()
            tab.goto(page.url, wait_until="load", timeout=60_000)
            if page.action:
                page.action(tab)
            deadline = time.monotonic() + WATCH_S
            while time.monotonic() < deadline:
                _sample(psutil, outcome)
                time.sleep(1)
    except Exception as err:  # a page that did not load measures nothing
        outcome.error = f"{type(err).__name__}: {str(err).splitlines()[0][:200]}"
    return outcome


def report(outcomes: List[Outcome]) -> str:
    rows = ["| Page | Identity | Peak tab RSS | Most mappings of one file | Result |",
            "|---|---|---|---|---|"]
    for o in outcomes:
        result = ("not measured: " + o.error) if o.error else ("**over the limit**" if o.breached else "ok")
        rows.append(f"| {o.page} | {o.os} | {o.peak_rss_mb} MB | {o.max_mappings} ({o.most_mapped}) | {result} |")
    return "\n".join([
        f"Limits: {MAX_FILE_MAPPINGS} mappings of one file, {MAX_RSS_MB} MB per tab, "
        f"watched for {WATCH_S} s after each page's action.", "", *rows, ""])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--report", type=Path, help="also write the report here, as Markdown")
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.error("reads /proc/<pid>/maps, so it runs on Linux only")

    outcomes = []
    for page in PAGES:
        for os in IDENTITY_OSES:
            outcome = visit(args.binary, page, os)
            log(f"{page.name} as {os}: {outcome.peak_rss_mb} MB, {outcome.max_mappings} mappings of "
                f"{outcome.most_mapped or '-'}{' (' + outcome.error + ')' if outcome.error else ''}")
            outcomes.append(outcome)

    text = report(outcomes)
    print(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    breached = any(o.breached for o in outcomes)
    set_output("breached", "true" if breached else "false")
    if breached:
        return 1
    # Every page unmeasured is a broken run, not a pass.
    return 2 if all(o.error for o in outcomes) else 0


if __name__ == "__main__":
    sys.exit(main())
