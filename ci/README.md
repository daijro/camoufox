# The test pipeline

Everything that runs a suite against Camoucat. The same definition runs on a
pull request, on a push to `main`, before every release (through
`release.yml`), and for any caller of the `workflow_call` trigger that wants a
specific browser version, so there is one meaning of "the tests pass". Every job can be run locally
([Running a piece by hand](#running-a-piece-by-hand)).

```
resolve ── static ─────────────── lint, tribal rules, skiplist, self-tests  (seconds)
             └─ build or fetch ─┬─ patch guards × 3 + skiplist audit
                                ├─ build-tester ─────── 8 fingerprint profiles
                                └─ once guards and build-tester pass:
                                     ├─ playwright × 6 shards   (upstream suite + our own)
                                     ├─ native ───────── leaks, contexts, crash recovery
                                     ├─ sundial ──────── stealth grade
                                     └─ growth × 7 shards  memory growth, one test per runner
                             │
                          summary ──► one comment on the PR ──► gate: "All tests passed"
```

A push to `main` whose tree a passing pull request run already tested (nothing
else merged in between) runs none of that again. `resolve` finds the run
(`ci.carry`), `carry-browser` takes over the browser it tested, `sundial` runs
against it, since a pull request from a fork has no credential for it, and
`summary` reports the carried results with this run's grade, the newest of each
from every attempt of the run (`ci.carry --results`). Each pull request
run records the tree it tested as a `tested-tree-<tree>` artifact. A push that
lands any other tree, or whose run's browser has expired (three days), is tested
in full.

## Jobs

| Job | Runner | What it proves |
|---|---|---|
| `static` | `ci.run_native --subset rules`, `pytest ci/tests`, `browser/scripts/check-input-dispatch.py` | Settled decisions still hold, the skiplist is valid, input goes through one chokepoint, the pipeline reports honestly |
| `build` / `fetch-browser` | `ci.run_prepare`, `ci.run_build` | The browser under test: built and packaged from this branch by the command a release's build runs, or the published release built from the same sources |
| `preflight` | `ci.run_prepare`, `ci.run_build --preflight` | Each target only a release builds (linux arm64, windows x86_64 and i686, macos x86_64 and arm64) configures, passes the export tiers, and compiles every source file a patch or an addition touches ([below](#what-a-release-builds)) |
| `patch-guards` | `ci.run_patch_guards --group spoofing\|automation\|parity`, `ci.run_skiplist_audit` | One guard per shipped behaviour ([`browser/tests/playwright/`](../browser/tests/playwright/README.md)); every skiplist entry still fails |
| `build-tester` | `ci.run_build_tester` | The raw binary against the anti-detect checks ([README](../browser/tests/build-tester/README.md)) |
| `playwright` | `ci.run_playwright --shard i/6` | Upstream playwright-python's suite, plus [`browser/tests/playwright/camoucat/`](../browser/tests/playwright/camoucat/README.md) |
| `native` | `ci.run_native --subset browser` | Leaks, context isolation, crash recovery ([below](#camoucats-own-suite)) |
| `growth` | `ci.run_native --subset growth --shard i/2` | Memory growth, in two shards |
| `carry-browser` | | A carried push to `main`: the pull request run's browser, cached for `main` when it was built |
| `sundial` | `ci.run_sundial` | The stealth grade ([below](#stealth-grade)) |
| `summary` | `ci.summarize` | Folds every result into one table and a pull request comment |
| `gate` | | The required check, **`All tests passed`** |

## The driver

This repository builds the browser. The drivers that launch it, the Python and
TypeScript launchers, are developed in
[CamouBrowser/camoucore](https://github.com/CamouBrowser/camoucore) and
published there in the one `camoucore` package (PyPI and npm), as
`camoucore.camoucat` (npm: `camoucore/camoucat`). Driver and launcher changes
(Python and TypeScript, fingerprints, the CLI, the MCP server) go to camoucore:
the static job's `python3 -m ci.check_no_driver` fails a pull request that adds
`python/`, `typescript/`, any `camoucat/` module but its `__init__.py` (camoucore's
`wrapper-init.py`, byte for byte) and `__main__.py`, or Python or TypeScript
outside `browser/`, `ci/`, `.github/` and `packages/camoufox/`. It also fails a test that imports
`camoucat.<module>` for a module camoucore.camoucat does not have: core modules such as `virtdisplay`, `fpgen_model` and `_warnings` are
`camoucore.<module>`.

What this repository still releases is the `camoucat` package on PyPI and npm,
a **release wrapper** with no launcher code of its own, laid out as camoucore's
[RELEASING.md](https://github.com/CamouBrowser/camoucore/blob/main/RELEASING.md)
("The wrapper packages") says, in [`packages/camoucat/`](../packages/camoucat):

| File | What it is |
|---|---|
| [`pypi/pyproject.toml`](../packages/camoucat/pypi/pyproject.toml) | `camoucat` on PyPI: depends on `camoucore==X.Y.Z` (and `camoucore[geoip]==X.Y.Z` for the `geoip` extra); the `camoucat` console script is `camoucore.camoucat.__main__:cli` |
| [`pypi/camoucat/`](../packages/camoucat/pypi/camoucat) | `import camoucat` re-exports `camoucore.camoucat`, and `__init__.py` (camoucore's `browser-ci/src/camou_browser_ci/wrapper-init.py`, byte for byte) makes every `camoucat.<m>` the same module as `camoucore.camoucat.<m>`, so a new camoucore module needs nothing here; `__main__.py` makes `python -m camoucat` the CLI |
| [`npm/`](../packages/camoucat/npm) | `camoucat` on npm: depends on `camoucore` `X.Y.Z` with a `playwright-core` peer; `index.js` re-exports `camoucore/camoucat` and the `camoucat` bin imports `camoucore/camoucat/cli.js` |
| [`pypi/camoucat_pin/browser-pin.json`](../packages/camoucat/pypi/camoucat_pin/browser-pin.json) and `npm/camoucat_pin/browser-pin.json` | The browser release this wrapper was tested with, byte-identical copies. `{}` in the checkout; `release.yml` stamps both. The launcher reads it before its own as `importlib.resources.files("camoucat_pin") / "browser-pin.json"` (Python) or `camoucat/camoucat_pin/browser-pin.json` (npm) |
| [`pypi/README.md`](../packages/camoucat/pypi/README.md) | A link to the repository's README, which is the PyPI page; `ci.release stamp` replaces it with a copy |
| `pypi/camoucat/LICENSE`, `npm/LICENSE` | MIT, the wrapper's licence (camoucore's too). The browser sources stay under the root [LICENSE](../LICENSE) (MPL-2.0), which neither package ships |

Both manifests must pin the same exact camoucore version, and the two pin
copies must agree; `python3 -m ci.release driver` prints the version and fails
otherwise. `ci/check_wrapper.py` checks an installed wrapper against the
contract (every module aliased, the pin read is the wrapper's, both commands
run); `.github/actions/driver` and `release.yml` run it. The old `camoufox`
name has [packages of its own](#the-camoufox-packages). Raising the pin
is a pull request here, after camoucore has published that version.

Every job that drives the browser installs the driver the same way, through
[`.github/actions/driver`](../.github/actions/driver/action.yml):

| `ci/driver-ref` | What the jobs install |
|---|---|
| missing or empty (the default) | The wrapper from this checkout, `pip install "./packages/camoucat/pypi[<extras>]"`, which resolves the pinned `camoucore` from PyPI; where a job asks for npm, `packages/camoucat/npm` packed and installed with its pinned camoucore |
| a camoucore branch, tag or commit | That camoucore commit, checked out into `.ci-work/camoucore` and installed by its `scripts/install-driver.sh <wrapper> <venv> <npm-dir>` (`camoucat`, or `camoufox` for the static job's second install), then this checkout's wrapper on top without dependencies (`pip install --no-deps`, and `packages/camoucat/npm` packed and installed), so `camoucat` is that commit's launcher with this repository's pin |

The file holds one ref; lines starting with `#` are ignored. Set it on a branch
that needs unreleased driver code, and empty it again once that driver is
published and pinned ([A paired change](#a-paired-change)). While it is set,
`release.yml` publishes no wrapper (a prerelease skips the libraries, a stable
tag fails). A pull request names a camoucore branch; `main` names a full
commit, because the branch is deleted when its pull request merges and `main`
would then fail on a change it never made. The `resolve` job's
`python3 -m ci.check_driver_ref --on-main` fails `main` on anything else.

The generators that write driver data (`browser/scripts/gen-fonts-json.py`,
`gen-font-groups.py`) write into a camoucore checkout: `--camoucore <dir>`,
`CAMOUCORE_DIR`, or a `camoucore` directory next to this checkout. Their output
lands through a camoucore pull request. The drift checks here
(`verify-fonts.py`, `ci/tests/test_essential_aliases.py`,
`test_cpu_estimates.py`) compare the browser with the installed driver.

**The browser ships first, then the driver.** A driver checks the interface a
browser declares ([`browser/INTERFACE`](../browser/INTERFACE), copied into each
release's `manifest.json`) and launches only builds inside its own
`MIN_INTERFACE`..`INTERFACE` range. A change to what the browser reads or
accepts from a launcher bumps `browser/INTERFACE` here and raises the driver's
`INTERFACE` in camoucore, as a pair of pull requests. A change that neither
side reads (a patch fix, a new spoofed value inside an existing key) keeps the
interface and needs no driver change.

### A paired change

A change that needs both the browser and the driver is one pull request here
and one in camoucore. Each names the other and is tested on the other's head:
`ci/driver-ref` here names the camoucore branch, and camoucore's
`python/camoucat/browser-ref` names this pull request (`pull/<number>`), which
makes camoucore's CI run the `camoucat-dist` build this pull request's `build`
job uploaded. That build is kept for three days; camoucore's CI uses it only
from a branch of this repository or of a fork its
[`.github/browser-fork-owners`](https://github.com/CamouBrowser/camoucore/blob/main/.github/browser-fork-owners)
lists.

They land in this order, written once in camoucore's
[RELEASING.md](https://github.com/CamouBrowser/camoucore/blob/main/RELEASING.md#a-paired-change).
From a camoucore checkout, `scripts/pair.py <this pull request> <the camoucore
one>` checks the pair and prints the next step; it never merges or pushes
here.

1. Open both, each naming the other, and work until both are green on each
   other's head.
2. Write the camoucore pull request's head commit to `ci/driver-ref`, so `main`
   never names a branch. The camoucore branch is not force-pushed after this.
3. Merge the pull request here.
4. Release the browser (`release.yml`): with `ci/driver-ref` set, the browser
   alone. Published drivers keep launching the builds they already accept.
5. In camoucore, delete `browser-ref`, so its pull request is tested on that
   release, and merge it.
6. Release camoucore.
7. Here, in one pull request, empty `ci/driver-ref` and pin the wrapper to that
   camoucore (`pyproject.toml` and `package.json` in `packages/camoucat/`). The next release
   publishes the wrapper.

## Which browser, which suite

`ci/versions.py` answers both, and every entry point uses it:

| Question | Answer |
|---|---|
| Browser | `browser/upstream.sh`, or the version a caller passes |
| Suite | The newest released playwright-python tag whose pinned Firefox is not ahead of that browser, and which is below the Playwright ceiling the installed driver declares (its `playwright<X` requirement) |

Playwright trails Firefox and skips versions, so the suite's Firefox is often a
release or two behind the browser. That is the normal case; the summary says
which rule picked the tag. The ceiling exists because `camoucat.server` imports
a private Playwright API and every Playwright minor may change Juggler.

```bash
python3 -m ci.versions --json
python3 -m ci.versions --browser-version 153.0.4 --json
```

Only suite selection follows `--browser-version`; the build always reads
`upstream.sh`. `--check-upstream`, which the workflow passes, refuses a version
the branch does not pin, so an old browser is never judged against a new suite.
An upgrade to a new Firefox is therefore a branch that edits `upstream.sh`.

## The Playwright suite

Upstream playwright-python at the resolved tag, fetched fresh every run and run
unmodified. `ci/pw_camoucat_plugin.py` adapts the environment around it, and
`ci/suite.py` overlays [`browser/tests/playwright/camoucat/`](../browser/tests/playwright/camoucat/README.md).
Why there is no vendored copy: [`browser/tests/playwright/README.md`](../browser/tests/playwright/README.md#why-there-is-no-vendored-suite).

`ci/run_playwright.py` names its targets explicitly, so nothing is left out
silently:

| Targets | How they run |
|---|---|
| `tests/async/`, `tests/sync/` | One pytest process |
| `tests/common/`, `tests/test_reference_count_async.py` | Their own process: they start their own event loop |
| `tests/test_installation.py` | Excluded, with a reason |

`unclaimed()` fails the run if upstream adds a test path that is neither in
`TARGETS` nor in `EXCLUDED`.

### Isolated world first

Camoucat ships with Playwright's code in an isolated world, but upstream's tests
assume the main world (they read globals their own page scripts defined). Each
group therefore runs in up to three passes:

| Pass | `CI_WORLD` | What it establishes |
|---|---|---|
| 1 | `isolated` | The browser as users run it |
| 2 | `main` | The pass-1 failures again, isolation off |
| 3 | `main` | What failed in both, once more; normally empty |

A test that passes only in pass 2 is a **main-world fallback**: it counts as a
pass, and the summary reports `main_world_fallback_count`. That number is the
isolated-world conformance gap; a jump means the isolation boundary moved. Both
rerun passes run only when the failure set is non-empty, because pytest's
`--last-failed` with nothing to filter reruns the whole group.

Pass 1 is cost-bounded: a 90 s per-test timeout, and upstream's own reruns off
(`CI=""`, because upstream's conftest overrides `--reruns`).

Some modules **hang** rather than fail under isolation. A Playwright feature
that works by replacing a page global, such as `route_web_socket` (which
replaces `window.WebSocket`) or a binding the page calls, lands in the isolated
world, so anything the page itself does never reaches it. In the sync API no
timeout can stop such a hang cleanly. Those modules are listed in
`ISOLATION_HANGS` in `ci/run_playwright.py` and run directly in the main world,
counted as fallbacks. The `route_web_socket` gap is real for users too:
[#775](https://github.com/daijro/camoucat/issues/775).

### The skiplist

[`ci/skiplist.yml`](skiplist.yml) deselects the upstream tests Camoucat fails on
purpose, each with a reason (`ci/summarize.py` rejects an entry without one).
A reason is not evidence, so `ci/run_skiplist_audit.py` runs every entry in the
main world with the skiplist off and **fails the build if a skipped test
passes**. An entry whose test passes or fails with machine speed names, in
`checked_by`, the patch guard that checks its reason instead.
`ISOLATION_HANGS` is a different list: those tests pass in the main
world, so they would fail the audit, and `test_isolation_hangs_are_not_in_the_skiplist`
keeps the two apart.

The entries cover keyboard input Camoucat presses as a real keyboard would,
client certificates the browser must present during the TLS handshake,
HTTPS-First through upstream's GET-only test proxy, the popup blocker Camoucat
keeps on, and scrollbars Camoucat does not hide in headless mode. CI is the
authority on what fails; a local run is a hypothesis.

## Camoucat's own suite

`browser/tests/native/` covers what the Playwright suite cannot ask about:

| Area | What it checks |
|---|---|
| Leaks | Launching and killing browsers leaves no file descriptors, sockets, child processes or X11 lock files, and the cost does not grow with launch count |
| Contexts versus browsers | Two contexts in one browser get different fingerprints; two pages in one context get the same one |
| Crashes | Killing the browser, the X server, a content process or the driver mid-run leaves nothing behind, and the next launch works (`test_crash_recovery.py`) |
| Memory growth | One mechanism (iframes, canvas readback, WebGL contexts, workers, script compilation, font measurement) driven N and 4N times, under each identity OS, retains a bounded amount once collected (`test_memory_growth.py`, the `growth` job) |
| Settled decisions | Every mechanically checkable rule in [`ci/tribal-rules.yml`](tribal-rules.yml) (`test_tribal_rules.py`) |
| GPU display | `headless="virtual-gpu"` renders on the card `CAMOUCAT_GPU` names, the identity claims that card, and the Xorg server exits with the browser (`test_gpu_display.py`). No runner has a GPU, so the `gpu` subset is run by hand and is not part of `all` |

## Stealth grade

`ci/run_sundial.py` reports **a letter grade and a count**, nothing else: no
vector name, value or source, and no per-category breakdown. Everything that
leaves `redact()` is checked against a whitelist (`_PUBLISHABLE`), so adding a
field fails the run. The request asks for the score only (`?auto=1&score=1`),
and a full report arriving anyway fails the run.

```json
{ "grade": "A", "checks_total": 412, "checks_passed": 403, "pass_rate": 0.978,
  "out_of_scope_failed": 6, "cross_os_total": 24, "cross_os_passed": 5,
  "os": "linux", "sundial_version": "0.3.1", "schema_version": 1 }
```

| Setting | Where |
|---|---|
| On/off switch, gated categories, `min_pass_rate` | [`ci/sundial.yml`](sundial.yml) |
| Credential | `SUNDIAL_AUTOMATION_KEY` secret; `SUNDIAL_USERNAME` is optional |
| Keep an encrypted full report for yourself | `SUNDIAL_REPORT_AGE_RECIPIENT` (an `age` public key) |

Cross-OS checks read the host rather than the disguise, so they are counted
separately and never scored. Without a credential (a fork pull request) the job
is skipped and the summary says so.

To see which category fails, run locally; `--explain` is refused under GitHub
Actions:

```bash
python3 -m ci.run_sundial --explain --binary /path/to/camoucat-bin
```

## Blocking a merge

Branch protection on `main` requires one check, **`All tests passed`** (the
`gate` job), so the list does not change when a suite is added or resharded.
Anything that is not `success` fails it, including `skipped`, except:

| May be skipped | When |
|---|---|
| `build`, `preflight` | The browser was fetched, not compiled |
| `fetch-browser` | The browser was compiled, not fetched |
| `sundial` | Disabled in `ci/sundial.yml`, or no credential |
| `carry-browser` | The push to `main` was not carried |
| every suite but `sundial` | The push to `main` was carried; `summary` requires their results from the pull request run |

`sundial` may also record a `skip` result when the sundial service is
unreachable. A rejected credential, a full report, or a score under the floor
still fails.

The settings are in [`ci/branch-protection.json`](branch-protection.json). To
apply them (needs admin):

```bash
gh api -X PUT repos/<owner>/<repo>/branches/main/protection --input ci/branch-protection.json
```

| Setting | Why |
|---|---|
| `enforce_admins: false` | A maintainer can still merge when CI itself is broken |
| `strict: false` | A pull request need not be rebased onto `main` before merging; otherwise every push to `main` would force a rebuild of every open pull request |
| No required reviews | A solo maintainer cannot approve their own pull request |

## Cost control

Each tier gates the next, so a lint failure never reaches the build:

| Tier | Jobs | Time |
|---|---|---|
| 0 static | lint, self-tests, settled decisions | seconds |
| 1 browser | build and five preflights (browser sources changed) or fetch (they did not) | minutes to hours |
| 2a smoke | patch guards, skiplist audit, build-tester | about 15 min |
| 2b full | Playwright × 6, native, growth × 7, stealth | about 40 min |
| 3 gate | the required check | seconds |

| Mechanism | Effect |
|---|---|
| **Fetch instead of build** | A pull request that does not touch browser sources tests the published release built from exactly this tree's sources (`ci.release paired`). With no such release, it builds. |
| **Compiled-input cache** | The build cache is keyed on a hash of the compiled inputs only (`ci/browser_inputs.py`). On a hit the browser is restored and this branch's Juggler JavaScript and other resources, the files Juggler's `moz.build` lists in `FINAL_TARGET_FILES`, are laid over it. Everything else, including any new file type, counts as native and forces a build. |
| **No partial restore** | That cache has no `restore-keys`: a partial match would hand the tests a browser built from different sources. A self-test checks the key covers every browser-affecting path. |
| **Warm ccache** | Pushes to `main` that build, and a twice-weekly schedule, keep the ccache from being evicted; pull requests restore it. A carried push builds nothing, so it caches the pull request's browser under the compiled-input key instead. |
| **Carried pushes** | A push to `main` that lands the tree its pull request run tested reuses that run's results ([above](#the-test-pipeline)). |
| **PGO and LTO** | Every build uses Mozilla's PGO profile for the same Firefox and links libxul with cross-language LTO, as a release does ([`builds-are-optimized-like-stock`](tribal-rules.yml)). ccache caches the compiles, not that link, so a warm build still pays for it. |
| **Network retries only** | `ci.run_prepare` (`setup-minimal`, `dir`, `mozbootstrap`) retries only failures that read as transient network errors. A failed hunk or compile error fails at once. |

Pushing to a branch cancels its running build (`cancel-in-progress`).

## What a release builds

A release builds six targets and a pull request builds one. Every step of a
release's build therefore also runs on a pull request
([`one-build-entry-point`](tribal-rules.yml)):

| | Pull request | Release |
|---|---|---|
| Runner setup | [`build-host`](../.github/actions/build-host/action.yml) | the same action |
| Source tree | `ci.run_prepare` | the same |
| linux x86_64 | `ci.run_build`: `multibuild.py` retargets, builds and packages | the same command |
| The other five targets | `ci.run_build --preflight`: `multibuild.py` retargets, then [`preflight.py`](../browser/scripts/preflight.py) configures, runs the `pre-export`, `export` and `pre-compile` tiers and compiles the objects of every patched or added source file | `ci.run_build`: the full build |

A preflight does not link or package, so a link error on a cross-compiled
target is still found by a release. Its compiles are cached per target, and a
target that passed is not preflighted again until the browser's compiled
inputs, `build-host` or the runner scripts change; the twice-weekly scheduled
run preflights every target regardless.

## Releases

One workflow, [`release.yml`](../.github/workflows/release.yml), makes every
browser release, on a **train**: on the 1st and 15th of each month the newest
browser **prerelease** is promoted to **stable**, and a new prerelease is cut
from `main`. Merges are tested by `tests.yml` but not released, so users see two
releases a month rather than one per merge. The same run publishes the
`camoucat` wrapper ([The driver](#the-driver)) when anything it ships changed:
`<next>bN` to PyPI and `<next>-beta.N` to npm `next` on a cut, `X.Y.Z` to PyPI
and npm `latest` on a `vX.Y.Z` tag. The driver itself is released from
camoucore, after the browser it needs.

```
1st and 15th ─► plan ──────────────► hand-off ─────────────────────► cut
 (schedule)    (newest library      (tags vX.Y.Z at the              │
                prerelease, no open  prerelease's commit and         │
                regression)          dispatches on the tag)          │
                                       │                             │
     ┌─────────────────────────────────┘                             │
     ▼                                                               │
tag vX.Y.Z ─► plan ─► build-library ─► promote-browser ─► publish    │
 (pushed, or  (that commit's own workflow and ci/)                   │
  dispatched on)                                                     │
     ┌───────────────────────────────────────────────────────────────┘
     ▼
dispatch on main ─► ubo ─► tests ─► plan ─► build-browser ─► publish-browser
                  (AMO's  (tests.yml,       (only if its      v156.0.1-beta.N
                   newest) unless main's     sources changed)  (prerelease)
                           run passed it)
```

| Rule | Detail |
|---|---|
| The train | The scheduled run finds the newest library prerelease, creates its stable tag at the commit it was cut from, and dispatches `release.yml` on that tag; then its `cut` job dispatches `release.yml` on `main`. The promotion runs in the tag's run, so it uses the workflow and `ci/` of the commit it releases, never main's, which may have changed since (the train of 2026-12-01 failed that way). With nothing new since the last promotion it promotes nothing; a cut whose browser sources did not change publishes nothing. |
| A regression holds the train | While an issue labelled `regression` is open, the promotion fails and says which issues hold it; the cut still runs. The label must exist, so an empty answer means "none open", not "nobody could mark one". |
| Out of cycle | Run the Release workflow by hand on `main` (`gh workflow run release.yml --ref main`) to cut a prerelease now. To promote one now, push its stable tag (`vX.Y.Z`, the prerelease's version without `bN`) at the commit its `vX.Y.ZbN` tag points to. |
| Camoucat Pro ships with it | No browser release, beta or stable, is published before Camoucat Pro built from the same commit is ready. Pro's pipeline is private; it reports on the commit as the commit status `Camoucat Pro (beta)` or `Camoucat Pro (stable)`, and the `pro` job waits for it beside the builds. A failure, or no answer in time, stops the run with nothing published; `Re-run failed jobs` continues it, builds kept, once Pro passes. The train checks it before it creates the stable tag. A cut that changes only the library does not wait. |
| An urgent fix without Pro | `gh workflow run release.yml --ref main -f without_pro="<reason>"` (or `--ref vX.Y.Z` for a promotion) does not wait. The reason is in the run's log. |
| Only a tested commit is released | A cut calls `tests.yml` on its commit and continues only if it passes. A promotion requires `All tests passed` on the commit its release was built from, and that commit on `main`. |
| The browser is built only when its sources changed | `ci.browser_inputs.source_digest()` hashes the browser's sources. Each browser release carries a `manifest.json` with that digest, its commit, and the interface it speaks (`browser/INTERFACE`). A matching release is reused; otherwise `plan` takes the next unused `beta.N`. Nothing is committed: `ci.release set-build` writes the number into the build's tree. |
| uBlock Origin | Every browser package bundles the uBO release pinned in [`browser/scripts/data/ubo.json`](../browser/scripts/data/ubo.json) under `addons/UBO/` ([`browser/scripts/fetch-ubo.py`](../browser/scripts/fetch-ubo.py)), and the drivers load it from there. A cut reads the pin once, in the `ubo` job before `tests`, and hands it to the tests and every build, so the browser ships the uBO it was tested with. A bump is a reviewed commit (`fetch-ubo.py newest` prints the candidate). Its `manifest.json` (`ubo`) and release notes name it. A reused browser keeps the uBO it was built with. |
| Builds are attested | `gh attestation verify <file> --repo daijro/camoucat` |
| The pairing | `build-library` stamps the browser release built from the same sources into both copies of `browser-pin.json` and the wrapper versions into both manifests (`ci.release stamp --browser-tag <tag> --py-version <v> --npm-version <v>`), builds the wheel, sdist and npm tarball once, and checks that each installs and exposes the pin. To test a branch against a browser release, `ci.release stamp --browser-tag <tag>` without versions writes the pin into the installed packages, as `fetch-browser` does. |
| What publishes a wrapper | `ci.release lib-plan` publishes when anything the wrapper ships changed (`packages/camoucat/`, or the browser), each registry only if its package differs from the newest one there (`lib-diff`). It refuses a wrapper while `ci/driver-ref` is set or the pinned `camoucore` is missing from PyPI or npm: a stable tag fails, a prerelease publishes the browser alone. |
| Promotion | Refused unless the tag is a browser release, its commit is on `main`, and `All tests passed` succeeded on it. The release becomes stable and latest without a rebuild. |
| Failed publish | Re-run the failed jobs; every tag comes from `plan`. |
| Credentials | None stored. |

Releases cut before manifests existed (up to `v156.0.1-beta.32`) pair by the tag
`upstream.sh` names.

### The camoufox packages

Camoucat was called Camoufox. [`packages/camoufox/`](../packages/camoufox) holds the PyPI and npm
packages under that name. They carry no launcher and no pins: they depend on
`camoucat>=0.5.10`, so a new install gets the latest `camoucat`, and importing
or running them warns that the name changed. Because nothing in them follows a
release, they are published once, by hand, and again only if they themselves
change (raise both versions together). The version stays below 0.6, so
a project on npm's `^0.5.x` moves over on its next update. From `packages/camoufox/`:

```bash
(cd pypi && python3 -m build && twine upload dist/*)
cd npm && npm publish && npm deprecate camoufox "Camoufox is now Camoucat. Install camoucat instead."
```

The static job of every pull request installs both on the checkout's `camoucat`
and runs `ci/check_wrapper.py --launcher camoufox` on them.

### Real pages

[`real-pages.yml`](../.github/workflows/real-pages.yml) runs
`ci/run_real_pages.py` daily against the newest browser prerelease. It loads a
few real pages (an hCaptcha challenge, the Wikipedia portal) under each identity
OS. For each page it records the tab's peak RSS and the most times one file is
mapped into it. A file mapped hundreds of times is the shape of #1198, where
the tab made one font per named instance of one file; a healthy tab maps files
a few dozen times at most. A page over either limit opens an issue, one per
release. The run needs the network, so it gates nothing. A maintainer labels a
real regression `regression`, which holds the train. Dispatch it with `tag` to
check another release.

## Running a piece by hand

| Command | Needs a browser | What it runs |
|---|---|---|
| `python3 -m ci.run_prepare` | | `make setup-minimal`, `dir`, `mozbootstrap` |
| `python3 -m ci.run_build` | | The browser build and package for linux x86_64; `--target`, `--arch` for another |
| `python3 -m ci.run_build --target windows --arch x86_64 --preflight` | | Preflight one target |
| `python3 -m ci.run_patch_guards --binary <bin>` | yes | Patch guards; `--group spoofing\|automation\|parity`, `--only <name>` |
| `python3 -m ci.run_patch_guards --binary <bin> --only stock-gpu-parity` | yes | WebGL and WebGPU against stock Firefox of the same version, downloaded into `.ci-work` ([upgrade step](../docs/patch-upgrading-guide.md#browser-owned-gpu-values)) |
| `python3 -m ci.run_build_tester --binary <bin>` | yes | build-tester |
| `python3 -m ci.run_skiplist_audit --binary <bin>` | yes | Every skiplist entry still fails |
| `python3 -m ci.run_playwright --binary <bin>` | yes | The Playwright suite; `--shard 3/6` for one shard |
| `python3 -m ci.run_native --subset rules` | | Settled decisions |
| `python3 -m ci.run_native --subset browser --binary <bin>` | yes | Leaks, contexts, crashes |
| `python3 -m ci.run_native --subset growth --binary <bin>` | yes | Memory growth; `--shard 1/2` for half |
| `CAMOUCAT_GPU=<pci> python3 -m ci.run_native --subset gpu --binary <bin>` | yes | `headless="virtual-gpu"` on a real GPU |
| `python3 -m ci.run_sundial --binary <bin>` | yes | The stealth grade (needs the credential) |
| `python3 -m ci.run_real_pages --binary <bin>` | yes | [Real pages](#real-pages) under each identity OS (network, Linux) |
| `python3 -m ci.summarize --results-dir .ci-work/results` | | The summary table |
| `GITHUB_EVENT_NAME=schedule python3 -m ci.release target` | | What the train would promote |
| `python3 -m ci.release browser-plan` | | Whether a browser would be built or reused |
| `python3 -m ci.release paired` | | The release built from this tree |
| `python3 -m ci.release driver` | | The `camoucore` version the wrapper pins |
| `<venv>/bin/python ci/check_wrapper.py [--launcher camoufox] [--npm-dir DIR]` | | An installed wrapper is camoucore's launcher (run outside the checkout) |
| `python3 -m ci.check_no_driver` | | No launcher code in this repository, and no import of an unaliased `camoucat.<module>` |
| `python3 -m ci.check_driver_ref --on-main` | | `ci/driver-ref` is empty or a full camoucore commit, as `main` requires |
| `python3 browser/scripts/fetch-ubo.py resolve` | | The uBlock Origin release a cut would bundle |
| `make -C browser stage-ubo` | | Bundle it into your build tree's `dist/bin`, as packaging does |
| `python3 -m pytest ci/tests -q` | | The pipeline's own tests |

`<bin>` is a `camoucat-bin`; `make -C browser path` prints the one in your
build tree. Each runner writes one result file to `.ci-work/results/`
(`run_prepare` writes none). A required suite with no result file is a
**failure**, never a skip.

The runners, and `ci/tests`, import the `camoucat` driver: install it first,
through the wrapper (`pip install ".[geoip]"` at the root) or from a camoucore
checkout (`scripts/install-driver.sh camoucat <venv> -`).

## Self-tests

`ci/tests/` asserts the pipeline reports honestly: redaction leaks nothing,
skips carry reasons, shards partition exactly once, and version resolution never
picks a suite newer than the browser. They run in the `static` job.
