"""Enforce the decisions this repository has already made.

Every rule in `ci/tribal-rules.yml` was settled once, with evidence, usually
because someone proposed the opposite and it was rejected on the merits. Those
are exactly the decisions that get quietly undone -- by a contributor who has
not read the closed PRs, or by an agent rebasing patches at three in the
morning.

A comment explaining a decision only works on someone who reads it. A test
works on everyone.

Needs no browser: these are assertions about the source, so they run in the fast
static job and fail a pull request in seconds rather than after a 40-minute
build.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import inspect
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BROWSER = REPO_ROOT / "browser"
# The launcher half of a rule is checked against the installed launcher,
# camoucore.camoucat (the release camoucore, or the camoucore source
# ci/driver-ref selects); the `camoucat` package is only the wrapper's stubs.
# Its TypeScript twin is held to the same rules by camoucore's own tests.
# camoucore.camoucat is found as itself, not as camoucore's folder plus
# camoucat/: an editable install of a camoucore checkout maps it from
# python/camoucat/src.
_SPEC = importlib.util.find_spec("camoucore.camoucat") if importlib.util.find_spec("camoucore") else None
PACKAGE = Path(next(iter(_SPEC.submodule_search_locations))) if _SPEC else None

RULES_PATH = REPO_ROOT / "ci" / "tribal-rules.yml"


def load_rules() -> List[Dict[str, Any]]:
    import yaml

    return (yaml.safe_load(RULES_PATH.read_text(encoding="utf-8")) or {}).get("rules") or []


RULES = load_rules()
AUTOMATED = [r for r in RULES if r.get("check") == "automated"]


def rule(rule_id: str) -> Dict[str, Any]:
    for entry in RULES:
        if entry.get("id") == rule_id:
            return entry
    raise AssertionError(f"no rule {rule_id!r} in {RULES_PATH}")


def explain(rule_id: str) -> str:
    entry = rule(rule_id)
    evidence = "; ".join(entry.get("evidence") or [])
    return f"\n\nRule `{rule_id}` — {entry.get('title')}\n{' '.join(str(entry.get('rationale','')).split())}\nEvidence: {evidence}"


# ---------------------------------------------------------------------------
# the file itself
# ---------------------------------------------------------------------------


def test_every_rule_carries_evidence_and_a_rationale():
    """A rule nobody can trace gets deleted the first time it is inconvenient."""
    assert RULES, f"{RULES_PATH} has no rules"
    for entry in RULES:
        assert entry.get("id"), f"rule without an id: {entry}"
        assert entry.get("evidence"), f"rule {entry['id']} cites no issue, PR or commit"
        assert str(entry.get("rationale", "")).strip(), f"rule {entry['id']} says nothing about why"
        assert entry.get("check") in ("automated", "manual"), entry["id"]


def test_every_automated_rule_is_actually_asserted():
    """Marking a rule `automated` with no test is worse than marking it manual."""
    source = Path(__file__).read_text(encoding="utf-8")
    unasserted = [r["id"] for r in AUTOMATED if f'"{r["id"]}"' not in source and f"'{r['id']}'" not in source]
    assert not unasserted, (
        f"rules marked `check: automated` with no assertion in this file: {unasserted}. "
        "Either write the test or change the rule to `check: manual`."
    )


# ---------------------------------------------------------------------------
# virtual display
# ---------------------------------------------------------------------------




def test_virtual_display_default_is_1x1x24():
    from camoucat.product import PRODUCT

    assert PRODUCT.engine.virtual_screen == "1x1x24", (
        "The Xvfb default screen size changed." + explain("virtual-display-default-1x1x24")
    )


def test_the_screen_size_override_still_exists():
    from camoucore import virtdisplay

    from camoucat.product import PRODUCT

    assert PRODUCT.env_var(virtdisplay.SCREEN_KEY) == "CAMOUCAT_VIRTUAL_DISPLAY_SIZE", explain(
        "virtual-display-size-override-exists"
    )


def test_a_valid_override_is_honoured(monkeypatch):
    from camoucore import virtdisplay

    from camoucat.product import PRODUCT

    monkeypatch.setenv("CAMOUCAT_VIRTUAL_DISPLAY_SIZE", "1920x1080x24")
    assert virtdisplay._resolve_screen(PRODUCT) == "1920x1080x24", explain(
        "virtual-display-size-override-exists"
    )


def test_a_nonsense_override_is_rejected_rather_than_silently_ignored(monkeypatch):
    from camoucore import virtdisplay

    from camoucat.product import PRODUCT

    monkeypatch.setenv("CAMOUCAT_VIRTUAL_DISPLAY_SIZE", "enormous")
    with pytest.raises(Exception):
        virtdisplay._resolve_screen(PRODUCT)


def test_composite_extension_is_off_by_default():
    from camoucore import virtdisplay

    from camoucat.product import PRODUCT

    assert PRODUCT.env_var(virtdisplay.COMPOSITE_KEY) == "CAMOUCAT_VIRTUAL_DISPLAY_COMPOSITE", explain(
        "composite-extension-off"
    )
    args = [str(a) for a in virtdisplay.VirtualDisplay(PRODUCT).xvfb_args]
    # The flag is a pair: "-extension COMPOSITE" disables, "+extension" enables.
    # Asserting on the pair, not on the word, is the difference between checking
    # the setting and checking that the word is still spelled the same.
    assert "COMPOSITE" in args, "Xvfb no longer configures the Composite extension at all"
    assert args[args.index("COMPOSITE") - 1] == "-extension", (
        "Xvfb now starts with Composite ENABLED." + explain("composite-extension-off")
    )


def test_composite_can_still_be_turned_on(monkeypatch):
    from camoucore import virtdisplay

    from camoucat.product import PRODUCT

    monkeypatch.setenv("CAMOUCAT_VIRTUAL_DISPLAY_COMPOSITE", "1")
    args = [str(a) for a in virtdisplay.VirtualDisplay(PRODUCT).xvfb_args]
    assert args[args.index("COMPOSITE") - 1] == "+extension", (
        "the Composite escape hatch no longer works." + explain("composite-extension-off")
    )


def _xvfb_launch() -> Dict[str, Any]:
    """The argv and Popen kwargs Xvfb is launched with.

    Asserted against what is actually launched, not against the source text --
    a first draft of the displayfd test passed on the *comment* above the call,
    which is exactly the kind of vacuous assertion that makes a rule file worse
    than nothing.
    """
    from camoucore import virtdisplay

    from camoucat.product import PRODUCT

    captured: Dict[str, Any] = {}

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["kwargs"] = kwargs
            self.pid = 424242

        def poll(self):
            return None

    display = virtdisplay.VirtualDisplay(PRODUCT)
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(type(display), "xvfb_path", property(lambda self: "/usr/bin/Xvfb"))
        monkey.setattr(type(display), "setpriv_path", property(lambda self: "/usr/bin/setpriv"))
        monkey.setattr(virtdisplay.subprocess, "Popen", FakePopen)
        # get() blocks reading the display number back from a pipe the fake
        # never writes to; the bounded read is what makes that safe to do here.
        monkey.setattr(virtdisplay, "DISPLAYFD_READ_TIMEOUT_S", 0.2)
        try:
            display.get()
        except Exception:
            pass
    finally:
        monkey.undo()
    return captured


def test_displays_are_claimed_with_displayfd_not_a_lockfile_scan():
    captured = _xvfb_launch()
    cmd = captured.get("cmd") or []
    assert "-displayfd" in cmd, (
        "Xvfb is no longer launched with -displayfd, so display allocation has gone back "
        f"to a userspace race. argv was: {cmd}" + explain("displayfd-not-lockfile-scan")
    )
    assert captured.get("kwargs", {}).get("pass_fds"), (
        "the displayfd pipe is no longer passed through to the child, so Xvfb cannot "
        "report the number it chose." + explain("displayfd-not-lockfile-scan")
    )


def test_xvfb_carries_a_parent_death_signal():
    cmd = _xvfb_launch().get("cmd") or []
    assert cmd[:4] == ["/usr/bin/setpriv", "--pdeathsig", "TERM", "/usr/bin/Xvfb"], (
        "Xvfb is no longer launched under setpriv --pdeathsig TERM, so a launcher "
        f"killed by a signal strands it. argv was: {cmd}"
        + explain("xvfb-dies-with-its-launcher")
    )


def test_the_displayfd_read_is_bounded():
    from camoucore import virtdisplay

    timeout = virtdisplay.DISPLAYFD_READ_TIMEOUT_S
    assert isinstance(timeout, (int, float)) and timeout > 0, explain("displayfd-read-timeout")


def test_cleanup_is_not_gated_on_the_process_still_running():
    """The unlink must not sit behind a `poll() is None` check.

    Asserted structurally so it runs without Xvfb installed; the behavioural
    half is browser/tests/native/test_no_leaks.py::test_cleanup_runs_even_when_xvfb_already_died.
    """
    import ast as _ast

    from camoucore import virtdisplay

    tree = _ast.parse(inspect.getsource(virtdisplay.VirtualDisplay.kill).lstrip())
    parents = {}
    for node in _ast.walk(tree):
        for child in _ast.iter_child_nodes(node):
            parents[child] = node

    removes = [
        n for n in _ast.walk(tree)
        if isinstance(n, _ast.Call)
        and isinstance(n.func, _ast.Attribute)
        and n.func.attr == "remove"
    ]
    assert removes, "kill() no longer removes the X11 lock or socket at all"

    for call in removes:
        node = call
        while node in parents:
            node = parents[node]
            if isinstance(node, _ast.If) and "poll" in _ast.dump(node.test):
                raise AssertionError(
                    "the X11 cleanup is gated on the Xvfb process still running, so a "
                    "display whose Xvfb already died is never cleaned up."
                    + explain("xvfb-cleanup-runs-even-if-it-already-died")
                )


def test_kill_sigkills_reaps_and_unlinks():
    """All three halves of PR #652 and #618, read off the source.

    Asserted structurally rather than behaviourally so it runs without Xvfb
    installed; the behavioural half lives in test_no_leaks.py.
    """
    from camoucore import virtdisplay

    source = inspect.getsource(virtdisplay.VirtualDisplay.kill)
    assert "SIGKILL" in source, (
        "kill() no longer sends SIGKILL. The terminate-wait-kill ladder it replaced "
        "left zombie Xvfb processes." + explain("xvfb-sigkill-and-socket-cleanup")
    )
    assert ".wait(" in source, (
        "kill() no longer reaps the child, so Xvfb becomes a zombie."
        + explain("xvfb-sigkill-and-socket-cleanup")
    )
    assert "-lock" in source and "X11-unix" in source, (
        "kill() no longer removes the X11 lock and socket files, so the display number "
        "stays blocked for every later process." + explain("xvfb-sigkill-and-socket-cleanup")
    )


def _gpu_display(monkeypatch, tmp_path):
    """A GPU display whose config is installed, run as an unprivileged user."""
    from camoucore.launcher import gpudisplay as shared

    from camoucat import gpudisplay

    # The display's code is camoucore's (camoucore.launcher.gpudisplay), so the
    # host is patched there; camoucat binds its config and messages to it.
    gpu = gpudisplay.GpuDevice("0000:01:00.0", "/dev/dri/renderD129", None, "0x10de", "0x2c02", "nvidia")
    monkeypatch.setattr(shared, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(shared, "SYSTEM_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(shared.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(shared, "ACTIVE_VT", tmp_path / "no-vt")
    (tmp_path / gpudisplay.config_name(gpu)).write_text(gpudisplay.xorg_config(gpu))
    return gpudisplay.GpuDisplay(gpu)


def test_the_gpu_display_claims_its_display_with_displayfd(monkeypatch, tmp_path):
    from camoucore import virtdisplay

    captured = {}

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            captured["cmd"] = list(cmd)
            self.pid = 424242

        def poll(self):
            return None

    display = _gpu_display(monkeypatch, tmp_path)
    monkeypatch.setattr(virtdisplay.subprocess, "Popen", FakePopen)
    # The fake never reports a display; the bounded read makes that safe.
    monkeypatch.setattr(virtdisplay, "DISPLAYFD_READ_TIMEOUT_S", 0.2)
    with pytest.raises(Exception):
        display.get()

    assert "-displayfd" in captured.get("cmd", []), (
        f"the GPU display's Xorg is no longer launched with -displayfd: {captured.get('cmd')}"
        + explain("displayfd-not-lockfile-scan")
    )


def test_the_gpu_display_shares_the_vt(monkeypatch, tmp_path):
    argv = _gpu_display(monkeypatch, tmp_path)._command()
    for flag in ("-sharevts", "-novtswitch"):
        assert flag in argv, (
            f"the GPU display's Xorg runs without {flag}, so it can switch the console "
            "away from the user's desktop." + explain("gpu-display-shares-the-vt")
        )


def test_the_gpu_display_terminates_with_its_last_client(monkeypatch, tmp_path):
    from camoucore.launcher import gpudisplay

    argv = _gpu_display(monkeypatch, tmp_path)._command()
    assert "-terminate" in argv and "-noreset" not in argv, (
        f"the GPU display's Xorg no longer exits on its own: {argv}"
        + explain("gpu-display-terminates-with-its-last-client")
    )
    assert "X11_SETUP" in inspect.getsource(gpudisplay.GpuDisplay._ready), (
        "the launcher no longer holds a client on the GPU display, so a server no "
        "client reached never terminates." + explain("gpu-display-terminates-with-its-last-client")
    )


def test_the_gpu_is_bound_by_pci_address():
    from camoucat import gpudisplay

    gpu = gpudisplay.GpuDevice("0000:6f:00.0", "/dev/dri/renderD128", None, "0x1002", "0x744c", "amdgpu")
    config = gpudisplay.xorg_config(gpu)
    assert 'BusID       "PCI:111:0:0"' in config and "renderD" not in config, (
        "the GPU display's config no longer binds the card by PCI address."
        + explain("gpu-selected-by-pci-address")
    )
    assert "0000_6f_00_0" in gpudisplay.config_name(gpu), explain("gpu-selected-by-pci-address")


def test_an_open_render_node_is_not_gpu_use():
    from camoucat import gpudisplay

    assert not gpudisplay.drew_on_gpu("drm-driver:\tamdgpu\ndrm-engine-gfx:\t0 ns\ndrm-engine-capacity-gfx:\t1\n"), (
        "an idle render node now counts as rendering, and Firefox holds one in software too."
        + explain("gpu-use-is-read-from-the-kernel")
    )
    assert gpudisplay.drew_on_gpu("drm-engine-gfx:\t39907610 ns\n"), explain("gpu-use-is-read-from-the-kernel")


# ---------------------------------------------------------------------------
# dependencies
# ---------------------------------------------------------------------------


def _dependency_files():
    """Every file that can cause a pip install, except the package's own metadata."""
    out = []
    for pattern in ("**/requirements*.txt", "**/pyproject.toml", "**/setup.cfg"):
        for path in REPO_ROOT.glob(pattern):
            parts = set(path.relative_to(REPO_ROOT).parts)
            # .ci-work holds CI's own checkouts, such as the camoucore that
            # ci/driver-ref names, whose metadata is camoucore's, not ours.
            if parts & {"node_modules", ".venv", "venv", ".claude", ".ci-work"}:
                continue
            # Skip the generated Firefox tree and any fetched upstream checkout.
            if any(p.startswith("camoucat-1") or p.startswith("playwright-python-") for p in path.parts):
                continue
            out.append(path)
    return out


def test_no_third_party_camoucat_distribution_is_installed():
    """The only `camoucat` this repository installs is the official one.

    That is `camoucat` from PyPI (this repository's release wrapper) or the
    package it pins, `camoucore` (whose camoucore.camoucat is the launcher),
    optionally with extras and a version, or camoucore's source (an editable
    install of a camoucore checkout's python/ folder). The
    packages' dependency lines are checked like any requirement, quotes and trailing commas aside.

    build-tester generates the fingerprints it grades with, so whichever
    distribution provides `camoucat` *is* the thing under test. This caught a
    real one: build-tester/requirements.txt pinned `cloverlabs-camoufox` (the
    name before Camoucat) from #521 until the official package replaced it.
    """
    official = re.compile(r"(camoucat|camoucore)(\[[a-z0-9_,\s-]+\])?\s*([<>=!~]=?\s*[0-9][0-9a-z.*]*\s*,?\s*)*")
    offenders = []
    for path in _dependency_files():
        for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line or not re.search("camou(cat|fox)", line.lower()):
                continue
            # A PEP 621 dependency array entry: "camoucore==0.6.0",
            entry = line.rstrip(",").strip()
            if len(entry) > 1 and entry[0] == entry[-1] and entry[0] in "\"'":
                line = entry[1:-1].strip()
            if official.fullmatch(line):
                continue
            # camoucore's source of the same package.
            if line.startswith("-e ") and Path(line[3:].strip()).name == "python":
                continue
            # A console script into camoucore's launcher is not a dependency.
            if re.fullmatch(r'[\w-]+\s*=\s*"camoucore\.camou(cat|fox)[.:][\w.:]*"', line):
                continue
            # pyproject metadata (name/urls) is not a dependency.
            if any(line.startswith(k) for k in ("name", "repository", "homepage", "documentation", "#")):
                continue
            if "=" in line and not re.search("camou(cat|fox)", line.split("=")[0].lower()):
                continue
            offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line}")

    assert not offenders, (
        "a third-party camoucat distribution is being installed:\n  "
        + "\n  ".join(offenders)
        + explain("no-third-party-camoucat-distribution")
    )


# ---------------------------------------------------------------------------
# teardown
# ---------------------------------------------------------------------------


def _launcher_source(module_name):
    """The launcher module's source and that of camoucore's shared base it
    builds on (camoucore.launcher.<module>), where the session's teardown is."""
    sources = [inspect.getsource(importlib.import_module(module_name))]
    shared = f"camoucore.launcher.{module_name.rsplit('.', 1)[1]}"
    with contextlib.suppress(ModuleNotFoundError):
        sources.append(inspect.getsource(importlib.import_module(shared)))
    return "\n".join(sources)


@pytest.mark.parametrize("module_name", ["camoucat.async_api", "camoucat.sync_api"])
def test_launch_failure_tears_down_the_playwright_session(module_name):
    source = _launcher_source(module_name)
    assert "__aexit__" in source or "__exit__" in source, module_name
    assert "except BaseException" in source, (
        f"{module_name} no longer catches a failing launch to tear the session down."
        + explain("launch-failure-tears-down-playwright")
    )


@pytest.mark.parametrize("module_name", ["camoucat.async_api", "camoucat.sync_api"])
def test_close_failure_still_tears_down(module_name):
    source = _launcher_source(module_name)
    assert "finally:" in source, (
        f"{module_name} no longer guarantees teardown when close() raises -- which is "
        "precisely the path a crashed browser takes." + explain("close-failure-still-tears-down")
    )


# ---------------------------------------------------------------------------
# contexts and windows
# ---------------------------------------------------------------------------


def test_no_viewport_when_window_is_spoofed():
    from camoucat import utils

    for name in ("spoofs_window_dimensions", "attach_no_viewport_default"):
        assert callable(getattr(utils, name, None)), (
            f"camoucat.utils.{name} is gone; Playwright's default viewport deadlocks "
            "Juggler under a spoofed window." + explain("no-viewport-when-window-is-spoofed")
        )


def test_a_virtual_display_never_clamps_the_generated_screen():
    """The guard that makes the 1x1 default safe.

    Remove it and a 1x1 root window clamps every generated screen to 1x1, which
    would make the display size stop being a free choice -- so this rule and
    `virtual-display-default-1x1x24` stand or fall together.
    """
    import ast as _ast

    from camoucat import utils

    # Structural, via the syntax tree: find every `if` whose body calls
    # clamp_screen_to_display, and require virtual_display in its condition.
    # A plain substring search passes on any unrelated `not virtual_display`
    # elsewhere in the file -- which is how the first draft of this test failed
    # to notice the guard being removed.
    tree = _ast.parse(Path(utils.__file__).read_text(encoding="utf-8"))
    parents = {}
    for node in _ast.walk(tree):
        for child in _ast.iter_child_nodes(node):
            parents[child] = node

    def guarded_by_virtual_display(node) -> bool:
        """Does any enclosing `if` test virtual_display?"""
        while node in parents:
            node = parents[node]
            if isinstance(node, _ast.If) and "virtual_display" in _ast.dump(node.test):
                return True
            if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                return False
        return False

    call_sites = [
        n for n in _ast.walk(tree)
        if isinstance(n, _ast.Call)
        and isinstance(n.func, _ast.Name)
        and n.func.id == "clamp_screen_to_display"
    ]
    assert call_sites, (
        "clamp_screen_to_display is not called anywhere in camoucat.utils."
        + explain("virtual-display-skips-screen-clamp")
    )
    unguarded = [n.lineno for n in call_sites if not guarded_by_virtual_display(n)]
    assert not unguarded, (
        f"clamp_screen_to_display is reachable without checking virtual_display "
        f"(utils.py line(s) {unguarded}). A 1x1 Xvfb root would then clamp every "
        "generated screen down to 1x1." + explain("virtual-display-skips-screen-clamp")
    )


def test_virtual_display_teardown_is_attached_in_a_finally():
    """The virtual display must be killed even when browser.close() raises."""
    import ast as _ast

    from camoucat import utils

    for name in ("async_attach_vd", "sync_attach_vd"):
        source = inspect.getsource(getattr(utils, name))
        tree = _ast.parse(source.lstrip())
        kills_in_finally = any(
            isinstance(node, _ast.Try)
            and any(
                isinstance(n, _ast.Call)
                and isinstance(n.func, _ast.Attribute)
                and n.func.attr == "kill"
                for stmt in node.finalbody
                for n in _ast.walk(stmt)
            )
            for node in _ast.walk(tree)
        )
        assert kills_in_finally, (
            f"{name} no longer kills the virtual display in a finally block, so a browser "
            "that crashes on close leaks an Xvfb process and its X11 socket."
            + explain("close-failure-still-tears-down")
        )


def test_evaluate_is_isolated_by_default():
    """Isolation is the default; "mw:" is the deliberate way out.

    The upstream Playwright suite runs with isolation disabled because it
    asserts upstream semantics -- that must never become the default here.
    """
    juggler = BROWSER / "additions" / "juggler"
    haystack = ""
    for path in juggler.rglob("*.js"):
        haystack += path.read_text(encoding="utf-8", errors="replace")
    assert "mw:" in haystack, (
        "the main-world opt-in prefix is gone from additions/juggler."
        + explain("evaluate-is-isolated-by-default")
    )

    plugin = (REPO_ROOT / "ci" / "pw_camoucat_plugin.py").read_text(encoding="utf-8")
    assert "disableWorldIsolation" in plugin, (
        "the upstream-suite plugin no longer enables main-world execution explicitly, "
        "which suggests isolation is no longer the default."
        + explain("evaluate-is-isolated-by-default")
    )
    settings = (BROWSER / "settings" / "camoucat.cfg").read_text(encoding="utf-8", errors="replace")
    assert "disableWorldIsolation" not in settings or "true" not in settings.lower().split(
        "disableworldisolation"
    )[-1][:40], (
        "world isolation looks disabled in the shipped config. It is the reason this fork "
        "exists; only the conformance suite may turn it off."
        + explain("evaluate-is-isolated-by-default")
    )


# ---------------------------------------------------------------------------
# juggler frame lifecycle
# ---------------------------------------------------------------------------


def test_per_frame_state_reset_on_navigation_is_also_released_on_dispose():
    """The two teardown paths must agree about Camoucat's own per-frame fields.

    Frame.dispose() is inherited from upstream, which has no Camoucat-specific
    per-frame state, so a newly added field tends to get wired into the
    navigation path (_onGlobalObjectCleared) and nowhere else. A frame that is
    destroyed rather than navigated then keeps it -- and an iframe-heavy page
    destroys frames constantly.

    Compares the `this._x = null` assignments in the two methods rather than
    naming fields, so this keeps working for the next one somebody adds.
    """
    import re as _re

    source = (BROWSER / "additions" / "juggler" / "content" / "FrameTree.js").read_text(
        encoding="utf-8"
    )

    def bodies_of(method: str):
        """Every method of this name, since FrameTree.js defines three classes."""
        return [
            m.group(1)
            for m in _re.finditer(
                rf"\n  {_re.escape(method)}\(\) \{{(.*?)\n  \}}", source, _re.S
            )
        ]

    def body_of(method: str, *, containing: str) -> str:
        """The one belonging to the class we mean.

        FrameTree, Frame and Worker each define dispose(). Picking the first
        match compared Frame's _onGlobalObjectCleared against FrameTree's
        dispose() -- two different classes -- and reported a field as missing
        that had just been released. Anchor on a member only the intended class
        has instead.
        """
        found = [b for b in bodies_of(method) if containing in b]
        assert found, f"could not find a {method}() containing {containing!r} in FrameTree.js"
        return found[0]

    def nulled_fields(body: str) -> set:
        return set(_re.findall(r"this\.(_[A-Za-z0-9_]+)\s*=\s*null", body))

    # Both are Frame methods; _worldNameToContext is Frame's alone.
    on_cleared = nulled_fields(body_of("_onGlobalObjectCleared", containing="this._frameTree"))
    disposed = body_of("dispose", containing="_worldNameToContext")

    missing = sorted(
        field for field in on_cleared
        if field not in disposed
    )
    assert not missing, (
        "these per-frame fields are released when the document changes but not when "
        f"the frame is destroyed: {missing}. A destroyed frame keeps them, and an "
        "iframe-heavy page destroys frames continuously."
        + explain("per-frame-state-released-on-dispose")
    )


def test_network_patch_reads_the_spoofed_user_agent_once():
    patch = (BROWSER / "patches" / "network-patches.patch").read_text(encoding="utf-8")
    assert "static const nsCString* MaskedUserAgent()" in patch
    assert "mUserAgent.Assign(nsCString(value.value().c_str()));" not in patch, (
        "UserAgent() runs off the main thread; it must not rewrite the shared mUserAgent per call."
    )


def test_juggler_reads_current_websocket_event_signatures():
    source = (BROWSER / "additions" / "juggler" / "content" / "FrameTree.js").read_text(
        encoding="utf-8"
    )
    expected = {
        "webSocketClosed": "webSocketSerialID, httpChannelId, wasClean, code, reason",
        "frameReceived": "webSocketSerialID, httpChannelId, frame",
        "frameSent": "webSocketSerialID, httpChannelId, frame",
    }
    for callback, arguments in expected.items():
        match = re.search(rf"\b{callback}:\s*\(([^)]*)\)\s*=>", source)
        assert match, f"{callback} listener is missing from FrameTree.js"
        assert match.group(1) == arguments, (
            f"{callback} must read Firefox's current argument order; got ({match.group(1)})"
        )


def test_a_sandbox_held_over_a_page_window_is_nuked_not_just_dropped():
    """Dropping the reference leaves the compartment to the cycle collector.

    A Cu.Sandbox built with sandboxPrototype over a page window holds that
    window's global. Nuking severs the cross-compartment wrappers so the
    compartment can actually be reclaimed.
    """
    source = (BROWSER / "additions" / "juggler" / "content" / "FrameTree.js").read_text(
        encoding="utf-8"
    )
    if "Cu.Sandbox(" not in source or "_masterSandbox" not in source:
        pytest.skip("no cached sandbox in this version of FrameTree.js")
    assert "nukeSandbox" in source, (
        "FrameTree.js caches a Cu.Sandbox over a page window but never nukes it."
        + explain("per-frame-state-released-on-dispose")
    )


def test_instant_animations_are_an_opt_in():
    patch = (BROWSER / "patches" / "no-css-animations.patch").read_text(encoding="utf-8")
    assert 'MaskConfig::GetBool("instantAnimations")' in patch, explain("animations-run-on-stock-timing")
    assert "disableInstantAnimations" not in patch, explain("animations-run-on-stock-timing")


def test_spoofed_voices_complete_without_a_config_switch():
    patch = (BROWSER / "patches" / "voice-spoofing.patch").read_text(encoding="utf-8")
    assert "fakeCompletion" not in patch and "DispatchError(0, 0)" not in patch, (
        explain("spoofed-voices-speak")
    )


def test_media_codec_spoofing_answers_decoding_info():
    """decodingInfo() must agree with canPlayType() under media:spoof_codecs (#895).

    The browser guard (media-codec-decoding-info.py) cannot prove this on a
    host with a system H.264 decoder: there the real decoder answers first
    and the guard passes with the hook gone. This check holds the hook in
    media-codec-spoofing.patch itself, so neutering it fails everywhere.
    """
    patch = (BROWSER / "patches" / "media-codec-spoofing.patch").read_text(encoding="utf-8")
    why = "decodingInfo() must answer from media:spoof_codecs like canPlayType() does (#895)"
    # The support layer decodingInfo() actually asks: PDMFactorySupport's
    # synchronous and asynchronous queries, plus the strict decoder probe
    # that replaces the async answer while the codec-support cache is off
    # (its StaticPrefList default). All three fall back to the one scoped
    # answer, defined in PDMFactorySupport.cpp.
    for target in (
        "dom/media/platforms/PDMFactorySupport.cpp",
        "dom/media/platforms/PDMFactorySupport.h",
        "dom/media/platforms/PDMFactory.cpp",
        "dom/media/platforms/moz.build",
    ):
        assert f"diff --git a/{target} b/{target}" in patch, f"the patch does not hook {target}: {why}"
    definition = patch.index("media::DecodeSupportSet PDMFactorySupport::SpoofedDecodeSupport(")
    assert 'MaskConfig::GetBool("media:spoof_codecs")' in patch[definition:definition + 2000], why
    for mime in ('"video/avc"', '"video/hevc"', '"audio/mp4a-latm"'):
        assert mime in patch, f"{mime} dropped from the spoofed codec scope: {why}"
    assert "DecodeSupport::SoftwareDecode" in patch, why
    # Fallback only: the real answer is computed (and kept) before the
    # spoofed one is consulted, in the synchronous query. Bound the search
    # to this method's body: searching to the end of the patch would still
    # match a later fallback if this one were removed.
    is_supported = patch.index("media::DecodeSupportSet PDMFactorySupport::IsSupported(")
    is_supported_body = patch[
        is_supported : patch.index("PDMFactorySupport::IsSupportedAsync(", is_supported)
    ]
    assert "SpoofedDecodeSupport(" in is_supported_body, why
    # The strict probe (cache off) consults the same scoped answer; its body
    # ends at the next file's diff header.
    strict = patch.index("PDMFactory::StrictSupportsAsync(")
    strict_body = patch[strict : patch.index("diff --git ", strict)]
    assert "SpoofedDecodeSupport(" in strict_body, why
    # The browser guard that exercises the built browser is registered.
    guards = (REPO_ROOT / "ci" / "run_patch_guards.py").read_text(encoding="utf-8")
    assert '"media-codec-decoding-info"' in guards, why
    assert (BROWSER / "tests" / "playwright" / "patches" / "media-codec-decoding-info.py").exists(), why


def _live_properties() -> set:
    """Declared keys, less those marked removed (kept only for older libraries)."""
    return {
        entry["property"]
        for entry in json.loads((BROWSER / "settings" / "properties.json").read_text())
        if "removed" not in entry
    }


def test_no_glyph_spacing_seed_anywhere():
    """No config key, no setter, no shaper hook."""
    declared = _live_properties()
    assert "fonts:spacing_seed" not in declared, explain("no-glyph-spacing-noise")
    for source in [*sorted((BROWSER / "patches").rglob("*.patch")), PACKAGE / "fingerprints.py"]:
        assert "FontSpacingSeed" not in source.read_text(encoding="utf-8", errors="ignore"), (
            f"{source} still carries the spacing seed"
            + explain("no-glyph-spacing-noise")
        )


def test_no_audio_noise_anywhere():
    """No live config key, no patch hooking the render, no setter, no seed sent,
    and a guard holding the build to stock's recorded values."""
    rule_id = "audio-is-not-noised"
    assert "audio:seed" not in _live_properties(), explain(rule_id)
    patches = BROWSER / "patches"
    assert not (patches / "audio-fingerprint-manager.patch").exists(), explain(rule_id)
    for source in sorted(patches.rglob("*.patch")):
        text = source.read_text(encoding="utf-8", errors="ignore")
        for marker in ("AudioFingerprintManager", "SetAudioFingerprintSeed", "audio:seed"):
            assert marker not in text, (
                f"{source.relative_to(REPO_ROOT)} still carries {marker}" + explain(rule_id)
            )
    for launcher in ("fingerprints.py", "utils.py"):
        text = (PACKAGE / launcher).read_text(encoding="utf-8")
        assert "setAudioFingerprintSeed" not in text, (
            f"{launcher} still calls setAudioFingerprintSeed" + explain(rule_id)
        )
        assert not re.search(r"""config\[["']audio:seed["']\]\s*=""", text), (
            f"{launcher} still generates audio:seed" + explain(rule_id)
        )
    guard = BROWSER / "tests" / "playwright" / "patches" / "audio-matches-stock.py"
    assert guard.exists(), explain(rule_id)
    assert '"audio-matches-stock"' in (REPO_ROOT / "ci" / "run_patch_guards.py").read_text(), (
        "the audio-matches-stock guard is not registered" + explain(rule_id)
    )


def test_no_canvas_seed_is_declared_or_sent():
    """Nothing in the browser reads a canvas seed, so neither launcher sends one."""
    declared = _live_properties()
    assert not {k for k in declared if k.startswith("canvas:")}, explain("canvas-is-not-noised")
    for launcher in ("fingerprints.py",):
        assert "setCanvasSeed" not in (PACKAGE / launcher).read_text(encoding="utf-8"), (
            f"{launcher} still calls setCanvasSeed" + explain("canvas-is-not-noised")
        )


def test_cross_os_canvas_is_rfps_placeholder_and_spoofs_feed_baseline_protection():
    """The canvas cover is Firefox's RFP targets, identical in both launchers,
    and spoofed values go through baseline protection with the claimed OS."""
    from camoucat.host_rendering import BASELINE_OVERRIDES_PREF, CANVAS_PLACEHOLDER_TARGETS

    why = explain("cross-os-canvas-is-the-rfp-placeholder")
    assert BASELINE_OVERRIDES_PREF == "privacy.baselineFingerprintingProtection.overrides", why
    assert CANVAS_PLACEHOLDER_TARGETS == (
        "+CanvasImageExtractionPrompt",
        "+CanvasExtractionBeforeUserInputIsBlocked",
        "+CanvasExtractionFromThirdPartiesIsBlocked",
    ), why
    patches = BROWSER / "patches"
    screen = (patches / "screen-spoofing.patch").read_text(encoding="utf-8")
    assert "const nsAString& aPlatform" in screen, why
    # Formatting may wrap the condition, so compare the added lines joined up.
    added = " ".join(l[1:].strip() for l in screen.splitlines() if l.startswith("+"))
    assert "!availFromResolution && ScreenDimensionManager::GetDimensions" in added, why
    assert "rect.has_value() && !availFromResolution" in screen, why
    touch = (patches / "touchscreen-fingerprint-spoofing.patch").read_text(encoding="utf-8")
    assert "CollapseMaxTouchPoints(value.value())" in touch, why
    # The launchers claim those values as baseline protection reports them.
    from camoucat.fingerprints import BASELINE_MULTI_TOUCH_POINTS, BASELINE_TASKBAR_HEIGHT

    assert BASELINE_TASKBAR_HEIGHT == {"win": 48, "mac": 76, "lin": 0}, why
    assert BASELINE_MULTI_TOUCH_POINTS == 5, why


def test_webgpu_follows_the_claimed_device():
    """navigator.gpu follows Firefox's build rule for the claimed device, and
    the host's adapter is kept only behind the host's own GPU, in both launchers."""
    from camoucat.host_rendering import (
        FEATURE_BLOCKED_DEVICE,
        FEATURE_STATUS_OK,
        WEBGPU_BLOCKLIST_PREF,
        set_webgpu,
    )

    why = explain("webgpu-follows-the-claimed-device")
    assert (WEBGPU_BLOCKLIST_PREF, FEATURE_STATUS_OK, FEATURE_BLOCKED_DEVICE) == ("gfx.blacklist.webgpu", 1, 4), why

    nvidia = ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce GTX 980 Direct3D11 vs_5_0 ps_5_0), or similar")
    for target_os, gpu, host, want in (
        ("win", nvidia, nvidia, (True, FEATURE_STATUS_OK)),
        ("win", nvidia, None, (True, FEATURE_BLOCKED_DEVICE)),
        ("mac", ("Apple", "Apple M1, or similar"), None, (True, FEATURE_BLOCKED_DEVICE)),
        ("mac", ("Intel Inc.", "Intel(R) HD Graphics, or similar"), None, (False, None)),
        ("lin", nvidia, nvidia, (False, None)),
    ):
        prefs = {}
        set_webgpu(prefs, target_os, gpu, host)
        assert (prefs["dom.webgpu.enabled"], prefs.get(WEBGPU_BLOCKLIST_PREF)) == want, why


def test_webgl_browser_owned_values_follow_firefox():
    """A recording's browser-owned WebGL values are corrected for the shipped
    Firefox in both launchers, and the stock-parity guard that finds the next
    drift runs in CI."""
    from camoucat import webgl

    why = explain("webgl-browser-owned-values-follow-firefox")
    # Line width (33902) and point size (33901) ranges: WebGL1 takes WebGL2's
    # value for every parameter both report (one GL profile since Firefox 156).
    recorded = {"params": {"33902": {"value": [1, 2048]}, "33901": {"value": [1, 2047]}},
                "shaderPrecisionFormats": [], "supportedExtensions": []}
    webgl2 = {**recorded, "params": {"33902": {"value": [1, 1]}, "33901": {"value": [1, 255]}}}
    for target_os in ("win", "mac", "lin"):
        config = webgl.to_config({"vendor": "v", "renderer": "r", **recorded}, webgl2, target_os)
        assert config["webGl:parameters"]["33902"] == [1, 1], why
        assert config["webGl:parameters"]["33901"] == [1, 255], why
        assert ("EXT_depth_clamp" in config["webGl:supportedExtensions"]) == (target_os == "win"), why

    assert (BROWSER / "tests" / "playwright" / "patches" / "stock-gpu-parity.py").exists(), why
    assert '"stock-gpu-parity"' in (REPO_ROOT / "ci" / "run_patch_guards.py").read_text(encoding="utf-8"), why


def test_the_canvas_check_hashes_pixels_rather_than_a_data_url_prefix():
    """A truncated data URL is mostly PNG header, not image.

    Checks the paths that actually run. The first version of this test guarded a
    helper called canvasHash that nothing called -- the live collector had its
    own copy of the same truncation, so the rule passed while the defect stayed
    exactly where it was.
    """
    source = (
        BROWSER / "tests" / "build-tester" / "src" / "lib" / "checks" / "collectors.ts"
    ).read_text(encoding="utf-8")
    code = "\n".join(
        line for line in source.splitlines() if not line.strip().startswith("//")
    )

    # Every canvas readback in the collector, wherever it lives.
    offenders = []
    for marker in ("toDataURL().substring(", "url.substring(0, 100)"):
        if marker in code:
            offenders.append(marker)
    assert not offenders, (
        f"a canvas fingerprint is built from a truncated data URL: {offenders}"
        + explain("canvas-fingerprint-is-hashed-not-truncated")
    )
    assert code.count("simpleHash(ctx.getImageData") >= 2, (
        "the canvas and emoji-canvas fingerprints should both hash their pixels"
        + explain("canvas-fingerprint-is-hashed-not-truncated")
    )


# ---------------------------------------------------------------------------
# config schema
# ---------------------------------------------------------------------------


def _properties_ever_declared() -> Dict[str, str]:
    """Every key browser/settings/properties.json has declared, from git history."""
    path = "browser/settings/properties.json"
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert shallow == "false", "needs full git history (actions/checkout fetch-depth: 0)"
    # --follow, with the file's name at each commit: it lived at
    # settings/properties.json before the browser/ move.
    log = subprocess.run(
        ["git", "log", "--follow", "--format=commit %H", "--name-only", "--", path],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    commits = []
    for line in filter(None, log):
        if line.startswith("commit "):
            commit = line.split()[1]
        else:
            commits.append((commit, line))
    assert commits, f"git log found no history for {path}"
    seen: Dict[str, str] = {}
    for commit, name in commits:
        text = subprocess.run(
            ["git", "show", f"{commit}:{name}"],
            cwd=REPO_ROOT, capture_output=True, text=True,
        ).stdout
        if not text:
            continue  # the commit deleted or renamed the file
        for entry in json.loads(text):
            seen.setdefault(entry["property"], commit[:7])
    return seen


def test_no_config_key_is_ever_deleted():
    declared = {
        entry["property"]
        for entry in json.loads((BROWSER / "settings" / "properties.json").read_text())
    }
    deleted = {k: c for k, c in _properties_ever_declared().items() if k not in declared}
    assert not deleted, (
        "keys deleted from browser/settings/properties.json (last declared in the commit shown); "
        f"mark them \"removed\" instead: {sorted(deleted.items())}"
        + explain("config-keys-are-never-deleted")
    )


def test_git_keeps_every_patch_byte_for_byte():
    patches = subprocess.run(
        ["git", "ls-files", "browser/patches"], cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout
    attrs = subprocess.run(
        ["git", "check-attr", "--stdin", "text"], input=patches,
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    converted = [line.split(": ")[0] for line in attrs if not line.endswith(": text: unset")]
    assert patches and not converted, (
        f"git converts the line endings of {converted}; mark browser/patches `-text` in .gitattributes"
        + explain("patches-are-committed-byte-for-byte")
    )


# ---------------------------------------------------------------------------
# branding
# ---------------------------------------------------------------------------


def test_pages_see_an_official_firefox_build():
    """Rule: pages-see-firefox-not-camoucat."""
    mozconfig = (BROWSER / "assets" / "base.mozconfig").read_text(encoding="utf-8").splitlines()
    assert "export MOZILLA_OFFICIAL=1" in mozconfig, explain("pages-see-firefox-not-camoucat")
    assert "export MOZ_TELEMETRY_REPORTING=" in mozconfig, explain("pages-see-firefox-not-camoucat")
    jar = (BROWSER / "additions" / "browser" / "branding" / "camoucat" / "content" / "jar.mn").read_text(encoding="utf-8")
    entries = [line for line in jar.splitlines() if line.startswith("  content/branding/")]
    assert entries and all("(../../official/" in line for line in entries), explain("pages-see-firefox-not-camoucat")


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------


def test_every_build_is_optimized_like_stock():
    """Rule: builds-are-optimized-like-stock."""
    base = (BROWSER / "assets" / "base.mozconfig").read_text(encoding="utf-8").splitlines()
    for option in (
        "  x86_64-pc-linux-gnu|x86_64-pc-windows-msvc) ac_add_options --enable-lto=cross,full ;;",
        "  *) ac_add_options --enable-lto=cross ;;",
        "ac_add_options --enable-profile-use=cross",
        'ac_add_options --with-pgo-profile-path="$CAMOUCAT_PGO_PROFILE/merged.profdata"',
        'ac_add_options --with-pgo-jarlog="$CAMOUCAT_PGO_PROFILE/en-US.log"',
        "ac_add_options --enable-rust-simd",
    ):
        assert option in base, explain("builds-are-optimized-like-stock")
    # Only base.mozconfig decides it, so no target or workflow builds differently.
    others = [*(BROWSER / "assets").glob("*.mozconfig"), *(REPO_ROOT / ".github" / "workflows").glob("*.yml")]
    for path in others:
        if path.name != "base.mozconfig":
            text = path.read_text(encoding="utf-8")
            for marker in ("-lto", "MOZ_LTO", "profile-use", "profile-generate", "MOZ_PGO"):
                assert marker not in text, f"{path.name}" + explain("builds-are-optimized-like-stock")


def test_patches_never_edit_additions():
    """Rule: patches-never-edit-additions."""
    additions = BROWSER / "additions"
    provided = {str(f.relative_to(additions)) for f in additions.rglob("*") if f.is_file()}
    edited = [
        f"{patch.relative_to(BROWSER)}: {target}"
        for patch in sorted((BROWSER / "patches").rglob("*.patch"))
        for target in re.findall(r"^\+\+\+ b/(\S+)", patch.read_text(encoding="utf-8", errors="replace"), re.M)
        if target in provided
    ]
    assert not edited, "\n".join(edited) + explain("patches-never-edit-additions")


def test_one_build_entry_point():
    """Rule: one-build-entry-point."""
    builds = {
        ("tests.yml", "build"): "python3 -m ci.run_build",
        ("tests.yml", "preflight"): "python3 -m ci.run_build --target ${{ matrix.target }} --arch ${{ matrix.arch }} --preflight",
        ("release.yml", "build-browser"): "python3 -m ci.run_build --target ${{ matrix.target }} --arch ${{ matrix.arch }}",
    }
    import yaml

    for (workflow, job), command in builds.items():
        steps = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"][job]["steps"]
        lines = [line.strip() for step in steps for line in (step.get("run") or "").splitlines()
                 if not line.lstrip().startswith("#")]
        assert command in lines, f"{workflow}:{job} does not run `{command}`" + explain("one-build-entry-point")
        for direct in ("multibuild.py", "make build", "make -C browser build", "mach build", "make set-target"):
            assert not any(direct in line for line in lines), (
                f"{workflow}:{job} runs `{direct}` itself" + explain("one-build-entry-point"))
    assert '"multibuild.py", "--target", args.target, "--arch", args.arch' in (
        REPO_ROOT / "ci" / "run_build.py").read_text(encoding="utf-8"), explain("one-build-entry-point")


# ---------------------------------------------------------------------------
# juggler
# ---------------------------------------------------------------------------


def test_juggler_is_not_a_chrome_package():
    """Rule: juggler-is-not-a-chrome-package."""
    juggler = BROWSER / "additions" / "juggler"
    assert not (juggler / "jar.mn").exists(), explain("juggler-is-not-a-chrome-package")
    referencing = [
        str(f.relative_to(juggler)) for f in juggler.rglob("*")
        if f.is_file() and "chrome://juggler" in f.read_text(encoding="utf-8", errors="replace")
    ]
    assert not referencing, f"{referencing}\n" + explain("juggler-is-not-a-chrome-package")


# ---------------------------------------------------------------------------
# humanize
# ---------------------------------------------------------------------------


def test_the_launchers_take_the_smart_actions_page_reads_from_myuri():
    """Rule: humanize-smart-actions-are-myuris."""
    # The launcher's package and camoucore's shared launcher code, where the
    # humanize Playwright layer is (camoucore.launcher._humanize_playwright).
    shared = importlib.util.find_spec("camoucore.launcher")
    roots = [PACKAGE] + ([Path(next(iter(shared.submodule_search_locations)))] if shared else [])
    launchers = {
        "python": (roots, "*.py", "from myuri.page_functions import HIT_TEST_JS"),
    }
    for name, (dirs, pattern, import_line) in launchers.items():
        sources = {f: f.read_text(encoding="utf-8") for root in dirs for f in root.rglob(pattern)}
        own = [str(f) for f, text in sources.items() if "elementFromPoint" in text or "elementsFromPoint" in text]
        assert not own, f"{name} hit-tests the page itself in {own}" + explain("humanize-smart-actions-are-myuris")
        assert any(import_line in text and "myuri" in text for text in sources.values()), (
            f"{name} does not take HIT_TEST_JS from myuri" + explain("humanize-smart-actions-are-myuris"))
