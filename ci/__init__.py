"""Camoufox's test pipeline.

Everything that *runs* a suite and reports what happened lives here, and is
driven identically from a pull request, a push to main, and -- through
`workflow_call` -- any caller that needs to test a specific browser version.
That is deliberate: a version bump should be provable by running the same checks
a contributor's pull request runs, so there is exactly one definition of "the
tests pass".

  versions.py       which browser build, and which Playwright suite tests it
  suite.py          fetch and prepare that Playwright suite
  skiplist.yml      tests Camoufox cannot pass by design, each with a reason
  pw_camoufox_plugin.py   main-world execution, binary selection, skips, sharding
  run_*.py          one runner per suite; each writes one result file
  summarize.py      fold the result files into a verdict and a readable table

The stages both browser repositories run the same way (results, summarize,
versions, suite, sundial, the pytest plumbing, check_no_driver, check_wrapper,
check_driver_ref) live once, in camoucore's browser-ci/ (the package camou_browser_ci); their
files here are entry points onto it. `_bootstrap` puts that package on the
path, at the camoucore commit `ci/browser-ci-ref` names, before anything here
is imported; `_util` tells it which browser this is.
"""

from . import _bootstrap

_bootstrap.load()
