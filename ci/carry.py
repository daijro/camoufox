#!/usr/bin/env python3
"""Find the pull request run that already tested the tree a push to main landed.

A pull request run tests the pull request merged into main as main stood then.
When nothing else merged before it, the squashed commit on main has exactly that
tree, and testing it again proves nothing new. Each pull request run records its
tree as an artifact (`tested-tree-<tree>`, tests.yml's resolve job); a push to
main looks for a passing run of the merged pull request's head that recorded
main's tree, and carries its results instead of re-running them.

The run must still hold the browser it tested (`camoufox-dist`, kept three
days): the suites a pull request from a fork cannot run, the stealth check,
run on main against it.

The summary then takes the carried run's results with `--results`. A job
re-run on the pull request uploads its results again, so the results only the
first attempt wrote can lie past the first 100 artifacts, the one page
actions/download-artifact reads; this reads every page.

    python3 -m ci.carry --sha <main commit>
    python3 -m ci.carry --results <run id> --into <dir>
"""
from __future__ import annotations

import argparse
import io
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ci._util import gh_headers, http_json, run, set_output
from ci.release import REPO_ROOT, repo_name

API = "https://api.github.com"
TREE_ARTIFACT = "tested-tree-"
RESULTS_ARTIFACT = "results-"


@dataclass
class Carry:
    run_id: int
    built: bool  # the run compiled its browser, rather than fetching a release


def _pages(get: Callable[[str], dict], url: str, key: str) -> List[dict]:
    items: List[dict] = []
    for page in range(1, 11):
        batch = get(f"{url}{'&' if '?' in url else '?'}per_page=100&page={page}")[key]
        items += batch
        if len(batch) < 100:
            break
    return items


def find(sha: str, tree: str, get: Callable[[str], object]) -> tuple[Optional[Carry], str]:
    """The run to carry for main commit `sha` with tree `tree`, and why (not)."""
    repo = f"{API}/repos/{repo_name()}"
    merged = [p for p in get(f"{repo}/commits/{sha}/pulls") if p.get("merge_commit_sha") == sha]
    if not merged:
        return None, f"no pull request was merged as {sha[:10]}"
    pr = merged[0]
    runs = _pages(get, f"{repo}/actions/workflows/tests.yml/runs?event=pull_request"
                       f"&status=success&head_sha={pr['head']['sha']}", "workflow_runs")
    for wf in sorted(runs, key=lambda r: r["id"], reverse=True):
        artifacts = {a["name"] for a in _pages(get, f"{repo}/actions/runs/{wf['id']}/artifacts", "artifacts")
                     if not a["expired"]}
        if TREE_ARTIFACT + tree not in artifacts:
            continue
        if "camoufox-dist" not in artifacts:
            return None, f"run {wf['id']} of #{pr['number']} tested this tree, but its browser has expired"
        return Carry(wf["id"], "results-build" in artifacts), f"run {wf['id']} of #{pr['number']} tested this tree"
    return None, f"no passing run of #{pr['number']} tested this tree; main moved after it ran"


def download_results(run_id: int, into: Path, get: Callable[[str], object],
                     fetch: Callable[[str], bytes]) -> List[str]:
    """Unpack into `into` the newest of each results artifact run `run_id` holds; their names."""
    newest: Dict[str, dict] = {}
    for a in _pages(get, f"{API}/repos/{repo_name()}/actions/runs/{run_id}/artifacts", "artifacts"):
        if a["name"].startswith(RESULTS_ARTIFACT) and not a["expired"]:
            if a["id"] > newest.get(a["name"], {"id": -1})["id"]:
                newest[a["name"]] = a
    into.mkdir(parents=True, exist_ok=True)
    for a in newest.values():
        with zipfile.ZipFile(io.BytesIO(fetch(a["archive_download_url"]))) as z:
            z.extractall(into)
    return sorted(newest)


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "camoufox-ci"})
    # The archive URL redirects to storage that refuses a request still carrying the token.
    for key, value in gh_headers().items():
        req.add_unredirected_header(key, value)
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
        return resp.read()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sha", help="the main commit to find a run to carry for")
    mode.add_argument("--results", type=int, help="the carried run to take the results of")
    ap.add_argument("--into", type=Path, help="where --results unpacks them")
    args = ap.parse_args(argv)
    if args.results is not None:
        if args.into is None:
            ap.error("--results needs --into")
        names = download_results(args.results, args.into, lambda url: http_json(url, headers=gh_headers()), _fetch)
        print(f"carried from run {args.results}: {', '.join(names)}")
        return 0
    tree = run(["git", "rev-parse", f"{args.sha}^{{tree}}"], cwd=REPO_ROOT, check=True).stdout.strip()
    carry, why = find(args.sha, tree, lambda url: http_json(url, headers=gh_headers()))
    print(f"::notice::{'Carrying' if carry else 'Testing in full'}: {why}.")
    set_output("run", str(carry.run_id) if carry else "")
    set_output("built", "true" if carry and carry.built else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main())
