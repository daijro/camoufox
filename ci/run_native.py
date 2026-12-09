#!/usr/bin/env python3
"""Camoufox's own suite: leaks, context-vs-browser semantics, and settled decisions.

Everything the Playwright suites cannot ask about. Split in two so the cheap
half gives fast feedback:

  --subset rules     no browser needed. Asserts the decisions in
                     ci/tribal-rules.yml are still in force -- runs in seconds
                     in the static job and fails a pull request before anyone
                     waits 40 minutes for a build.

  --subset browser   needs a built binary. Launches browsers, kills them, and
                     proves nothing was left behind; checks that a context and a
                     browser mean what the project says they mean.

  --subset gpu       needs a binary and a GPU (CAMOUFOX_GPU names it), so it is
                     not part of "all": headless="virtual-gpu" renders on the
                     card and cleans up after itself.

Run:
    python3 -m ci.run_native --subset rules
    python3 -m ci.run_native --subset browser --binary path/to/camoufox-bin
    CAMOUFOX_GPU=01:00.0 python3 -m ci.run_native --subset gpu --binary path/to/camoufox-bin
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

from . import results
from ._pytest import parse_junit, parse_junit_skip_reasons, run_pytest
from ._util import REPO_ROOT, RESULTS_DIR, WORK_DIR, run
from .pw_camoufox_plugin import parse_shard

SUITE_DIR = REPO_ROOT / "browser" / "tests" / "native"

FILES = {
    "rules": ["test_tribal_rules.py"],
    "browser": [
        "test_no_leaks.py",
        "test_contexts_vs_browsers.py",
        "test_crash_recovery.py",
    ],
    # Slow by construction: each mechanism is churned twice, at n and 4n, to
    # measure whether growth scales with the count -- ~38 minutes in one
    # process. Kept out of "browser" and run with --shard, one test per
    # runner, so a pull request waits minutes for it rather than most of an hour.
    "growth": ["test_memory_growth.py"],
    # Needs a GPU, which no CI runner has, so "all" leaves it out; run it on a
    # machine with one, with CAMOUFOX_GPU naming the card.
    "gpu": ["test_gpu_display.py"],
}

# The only skips this gate tolerates, by the distinctive part of the reason
# each skip site passes. These judge nothing rather than miss a prerequisite:
# there was no separate driver to kill, no such process in this build's tree,
# growth under the noise floor leaves no slope to measure, this version of
# FrameTree.js caches no sandbox, or the run itself opted out of the virtual
# display tests (CI_SKIP_VIRTUAL_DISPLAY). Interpolated details -- a victim's
# name, a mechanism, the measurements -- are deliberately not spelled out.
# Everything else fails the gate: a missing Xvfb above all, because a skip
# reads as green and a runner without the prerequisite would pass having
# tested nothing (AGENTS.md: "A missing prerequisite fails in CI").
ALLOWED_SKIP_REASONS = (
    "no separate driver to kill",
    "process in this build's tree",
    "growth stayed under the noise floor",
    "no cached sandbox in this version of FrameTree.js",
    "virtual display tests disabled for this run",
)


def skip_is_allowed(reason: str) -> bool:
    """Whether a skip carrying `reason` may pass this gate. Fail closed."""
    return bool(reason) and any(allowed in reason for allowed in ALLOWED_SKIP_REASONS)


def collect(files: List[str], env: Dict[str, str]) -> List[str]:
    """The node ids pytest would run for `files`, in its order."""
    proc = run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *files],
        cwd=SUITE_DIR, env=env, timeout=300,
    )
    return [line.strip() for line in proc.stdout.splitlines() if "::" in line]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--subset", choices=["rules", "browser", "growth", "gpu", "all"], default="all"
    )
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument("--rounds", type=int, default=3, help="launch/close rounds for leak tests")
    parser.add_argument("--browsers", type=int, default=3, help="concurrent browsers to launch")
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--shard", help="run every n-th collected test, e.g. 3/7")
    args = parser.parse_args(argv)

    name = "native" if args.subset == "all" else f"native_{args.subset}"
    shard = parse_shard(args.shard)
    if shard:
        # summarize.py folds <name>-<i>of<n> back into <name>.
        name = f"{name}-{shard[0]}of{shard[1]}"
    result = results.GateResult(gate=name)
    result.metrics["subset"] = args.subset

    if args.subset == "gpu" and not os.environ.get("CAMOUFOX_GPU", "").strip():
        # test_gpu_display.py skips itself without a card, which would pass.
        result.note("no CAMOUFOX_GPU; the gpu subset needs the card under test named")
        result.finish(results.ERROR).save(args.results_dir)
        return 1

    files = (
        [f for name, group in FILES.items() if name != "gpu" for f in group]
        if args.subset == "all"
        else FILES[args.subset]
    )

    # The tests import the installed camoufox driver (.github/actions/driver);
    # the browser half also needs a binary to point at.
    env: dict = {}
    if args.subset != "rules":
        binary = args.binary
        if binary is None:
            from ._pytest import built_binary

            binary = built_binary()
        if not binary.exists():
            result.note(
                f"no built binary at {binary}. The browser half of this suite cannot run, "
                "and a suite that did not run has not passed."
            )
            result.finish(results.ERROR).save(args.results_dir)
            return 1
        env["CAMOUFOX_EXECUTABLE_PATH"] = str(binary.resolve())
        result.metrics["binary"] = str(binary)

    if shard:
        ids = collect(files, env)
        if not ids:
            result.note("collected no tests; the suite did not run")
            result.finish(results.ERROR).save(args.results_dir)
            return 1
        files = ids[shard[0] - 1 :: shard[1]]
        result.metrics["shard"] = f"{shard[0]}/{shard[1]}"
        if not files:
            result.note(f"shard {shard[0]}/{shard[1]} has no tests of the {len(ids)} collected")
            result.finish(results.PASS).save(args.results_dir)
            return 0

    junit = WORK_DIR / f"junit-{name}.xml"
    proc = run_pytest(
        cwd=SUITE_DIR,
        python=Path(sys.executable),
        args=[
            *files,
            "--rounds", str(args.rounds),
            "--browsers", str(args.browsers),
            # This suite is run from several places against several binaries;
            # a .pytest_cache left in the tree would make --last-failed and
            # friends carry state between them.
            "-p", "no:cacheprovider",
        ],
        junit=junit,
        env=env,
        timeout=args.timeout,
        # A leak round launches several browsers and waits for them to settle;
        # the default 180s per test is too tight for that.
        per_test_timeout=900,
    )

    outcomes = parse_junit(junit)
    if not outcomes:
        result.note(f"pytest exited {proc.code} with no junit output; the suite did not run")
        result.finish(results.ERROR).save(args.results_dir)
        return 1

    for tid, outcome in outcomes.items():
        result.record(tid, outcome)

    tally = result.tally()
    result.artifacts.append(junit.name)
    result.metrics["exit_code"] = proc.code
    result.note(
        f"{tally.get('pass', 0)} passed, {tally.get('fail', 0)} failed, "
        f"{tally.get('error', 0)} errored, {tally.get('skip', 0)} skipped "
        f"({tally.get('total', 0)} collected)"
    )

    # A tolerated skip is still recorded as a skip above; an untolerated one
    # fails the gate, naming the test and the reason it skipped, so a runner
    # missing a prerequisite (Xvfb above all) cannot pass having tested
    # nothing. A skipped test with no reason in junit fails too.
    skip_reasons = parse_junit_skip_reasons(junit)
    unallowed_skips = [
        tid
        for tid, outcome in outcomes.items()
        if outcome == "skip" and not skip_is_allowed(skip_reasons.get(tid, ""))
    ]
    for tid in unallowed_skips:
        result.note(
            f"skip outside the allowlist: {tid}: {skip_reasons.get(tid) or '(no reason)'}"
        )

    failing = tally.get("fail", 0) + tally.get("error", 0) + len(unallowed_skips)
    status = results.PASS if failing == 0 else results.FAIL
    result.finish(status).save(args.results_dir)
    return 0 if status == results.PASS else 1


if __name__ == "__main__":
    sys.exit(main())
