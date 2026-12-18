"""The release plan: which versions a train or a tag publishes, and which browser they pair with."""

import argparse
import json
import re
import shutil

import pytest
import yaml

from ci import browser_inputs, check_no_driver, release
from ci._util import read_upstream_sh
from ci.release import (
    is_gate_check,
    last_library_tag,
    library_changed,
    next_browser_release,
    paired_release,
    plan_prerelease,
    plan_stable,
    train_promotion,
)

PYPI = ["0.5.5", "0.5.6", "0.5.6b1"]
NPM = ["0.5.6"]


def test_a_cut_prereleases_the_checked_in_version_when_it_is_unreleased():
    plan = plan_prerelease("0.5.7", PYPI, NPM)
    assert (plan.py, plan.npm, plan.dist_tag) == ("0.5.7b1", "0.5.7-beta.1", "next")


def test_prerelease_numbers_count_up_across_both_registries():
    assert plan_prerelease("0.5.7", PYPI + ["0.5.7b1", "0.5.7b2"], NPM).py == "0.5.7b3"
    assert plan_prerelease("0.5.7", PYPI, NPM + ["0.5.7-beta.4"]).npm == "0.5.7-beta.5"


def test_after_a_release_the_next_prerelease_is_of_the_next_patch():
    """Never 0.5.7b3 after 0.5.7 shipped: pip would rank it below the release."""
    plan = plan_prerelease("0.5.7", PYPI + ["0.5.7"], NPM + ["0.5.7"])
    assert plan.py == "0.5.8b1"


def test_a_tag_publishes_its_own_version_as_latest():
    plan = plan_stable("v0.5.7", PYPI, NPM)
    assert (plan.py, plan.npm, plan.dist_tag) == ("0.5.7", "0.5.7", "latest")


@pytest.mark.parametrize("tag,why", [
    ("v0.5.6", "already published"),
    ("v0.5.4", "not newer"),
    ("v156.0.1-beta.33", "not a release tag"),
    ("0.5.7", "not a release tag"),
])
def test_a_tag_that_cannot_be_a_release_is_refused(tag, why):
    with pytest.raises(ValueError, match=why):
        plan_stable(tag, PYPI, NPM)


def test_browser_release_numbers_are_global_and_never_reused():
    tags = ["v152.0.4-beta.30", "v152.0.4-beta.31", "v156.0.1-beta.33", "v152.0.2-alpha.1", "font-bundle-v1"]
    assert next_browser_release("beta.32", tags) == "beta.34"
    assert next_browser_release("beta.40", tags) == "beta.40"  # upstream.sh is the floor
    assert next_browser_release("beta.32", []) == "beta.32"


def _released(tag, digest, **extra):
    return {"tag_name": tag, "manifest": release.manifest(tag, digest, "0" * 40), **extra}


def test_a_library_pairs_with_the_newest_non_draft_release_from_its_sources():
    releases = [
        _released("v156.0.1-beta.35", "aaa", draft=True),
        _released("v156.0.1-beta.34", "bbb"),
        _released("v156.0.1-beta.33", "aaa"),
        {"tag_name": "v152.0.4-beta.31", "assets": []},  # before manifests
    ]
    assert paired_release(releases, "aaa")["tag_name"] == "v156.0.1-beta.33"
    assert paired_release(releases, "ccc") is None


def test_a_release_without_a_manifest_asset_is_not_downloaded(monkeypatch):
    monkeypatch.setattr(release, "http_json", lambda url: pytest.fail(f"fetched {url}"))
    assert release.release_manifest({"tag_name": "v152.0.4-beta.30", "assets": [{"name": "a.zip"}]}) is None


def test_library_tags_order_as_versions_and_never_as_browser_tags():
    tags = ["v0.5.7b1", "v0.5.7b10", "v0.5.7b2", "v0.5.6", "v156.0.1-beta.33", "font-bundle-v1"]
    assert last_library_tag(tags) == "v0.5.7b10"
    assert last_library_tag(tags + ["v0.5.7"]) == "v0.5.7"
    assert last_library_tag(["v156.0.1-beta.33"]) is None
    # a library prerelease tag must not take a browser release number
    assert next_browser_release("beta.32", ["v0.5.7b40"]) == "beta.32"


def test_the_train_promotes_the_newest_prerelease_to_its_own_version():
    tags = ["v0.5.7", "v0.5.8b1", "v0.5.8b2", "v156.0.1-beta.38"]
    assert train_promotion(tags) == ("v0.5.8b2", "v0.5.8")


@pytest.mark.parametrize("tags", [
    ["v0.5.7", "v0.5.8b1", "v0.5.8"],  # nothing was cut since the last promotion
    ["v156.0.1-beta.38"],
    [],
])
def test_the_train_promotes_nothing_without_a_new_prerelease(tags):
    assert train_promotion(tags) is None


def _labels_and_issues(label_exists, issues):
    import urllib.error

    def fake(url, **_):
        if "/labels/" in url:
            if not label_exists:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return {"name": release.REGRESSION_LABEL}
        return issues
    return fake


@pytest.mark.parametrize("label_exists, issues", [
    (False, []),  # a missing label would read as "no regressions"
    (True, [{"number": 900}]),
])
def test_the_train_refuses_to_promote_over_a_regression(monkeypatch, label_exists, issues):
    monkeypatch.setattr(release, "http_json", _labels_and_issues(label_exists, issues))
    with pytest.raises(SystemExit):
        release.require_no_regressions()


def test_the_train_promotes_when_no_regression_is_open(monkeypatch):
    monkeypatch.setattr(release, "http_json", _labels_and_issues(True, []))
    release.require_no_regressions()


def _target(monkeypatch, tmp_path, event, ref):
    out = tmp_path / "out"
    out.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setenv("GITHUB_REF_NAME", ref.rsplit("/", 1)[-1])
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    release.cmd_target(argparse.Namespace())
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_a_stable_tag_promotes_its_own_commit(monkeypatch, tmp_path, event):
    assert _target(monkeypatch, tmp_path, event, "refs/tags/v0.5.10") == {"sha": "a" * 40, "tag": "v0.5.10"}


def test_the_train_hands_its_promotion_to_the_prereleases_commit(monkeypatch, tmp_path):
    """The schedule runs main's workflow, which may call ci/ commands the
    prerelease's commit does not have (the train of 2026-12-01 failed on one), so
    it releases nothing itself: no `sha`, only what to hand off."""
    sha = "b" * 40

    def fake_run(cmd, **_):
        out = "v0.5.9\nv0.5.10b3\nv159.0-beta.44" if cmd[:2] == ["git", "tag"] else sha
        return argparse.Namespace(stdout=out, ok=True)

    monkeypatch.setattr(release, "run", fake_run)
    monkeypatch.setattr(release, "require_no_regressions", lambda: None)
    asked = []
    monkeypatch.setattr(release, "require_pro", asked.append)
    assert _target(monkeypatch, tmp_path, "schedule", "refs/heads/main") == {
        "train_sha": sha, "train_tag": "v0.5.10"}
    assert asked == [sha]


def test_a_prerelease_is_cut_from_main_only(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/topic")
    with pytest.raises(SystemExit):
        release.cmd_target(argparse.Namespace())


PRO_BETA, PRO_STABLE = release.PRO_STATUS["prerelease"], release.PRO_STATUS["stable"]


def _status(context, state, description=""):
    return {"context": context, "state": state, "description": description}


def test_pro_status_is_the_newest_of_its_own_channel(monkeypatch):
    # GitHub lists statuses newest first.
    statuses = [_status("other", "failure"), _status(PRO_STABLE, "pending"),
                _status(PRO_BETA, "success", "ready"), _status(PRO_BETA, "failure")]
    monkeypatch.setattr(release, "http_json", lambda url, **_: statuses)
    assert release.pro_status("a" * 40, "prerelease") == ("success", "ready")
    assert release.pro_status("a" * 40, "stable")[0] == "pending"
    statuses.clear()
    assert release.pro_status("a" * 40, "stable")[0] == "missing"


def _pro_wait(monkeypatch, states, channel="prerelease", timeout=60):
    """Run pro-wait against a sequence of states; returns the commits asked about and the sleeps taken."""
    asked, slept, left = [], [], list(states)

    def status(sha, chan):
        assert chan == channel
        asked.append(sha)
        return (left.pop(0) if len(left) > 1 else left[0]), ""

    monkeypatch.delenv("WITHOUT_PRO", raising=False)
    monkeypatch.setattr(release, "_head", lambda: "a" * 40)
    monkeypatch.setattr(release, "browser_commit", lambda root=None: "c" * 40)
    monkeypatch.setattr(release, "pro_status", status)
    monkeypatch.setattr(release.time, "sleep", slept.append)
    release.cmd_pro_wait(argparse.Namespace(channel=channel, timeout_minutes=timeout, poll_seconds=1))
    return asked, slept


def test_a_release_waits_for_pro(monkeypatch):
    asked, slept = _pro_wait(monkeypatch, ["missing", "pending", "success"])
    assert asked == ["a" * 40] * 3 and len(slept) == 2


def test_a_promotion_asks_about_the_commit_its_browser_was_built_from(monkeypatch):
    """A library-only prerelease is cut from a later commit than its browser, which Pro never built."""
    assert _pro_wait(monkeypatch, ["success"], channel="stable")[0] == ["c" * 40]


@pytest.mark.parametrize("state, timeout", [
    ("failure", 60), ("error", 60), ("pending", 0), ("missing", 0)])
def test_nothing_is_released_when_pro_fails_or_never_reports(monkeypatch, state, timeout):
    with pytest.raises(SystemExit):
        _pro_wait(monkeypatch, [state], timeout=timeout)


def test_a_release_without_pro_takes_a_reason(monkeypatch):
    def never(*_):
        raise AssertionError("asked for Pro's status")

    monkeypatch.setattr(release, "pro_status", never)
    args = argparse.Namespace(channel="stable", timeout_minutes=0, poll_seconds=0)
    monkeypatch.setenv("WITHOUT_PRO", "CVE fix")
    assert release.cmd_pro_wait(args) == 0
    monkeypatch.setenv("WITHOUT_PRO", "  ")  # blank is no reason: it waits for Pro as usual
    monkeypatch.setattr(release, "browser_commit", lambda root=None: "c" * 40)
    with pytest.raises(AssertionError):
        release.cmd_pro_wait(args)


@pytest.mark.parametrize("tags, commit", [
    ("v0.5.10b3\nv159.0-beta.44", "b" * 40),  # the browser was built from this commit
    ("v0.5.10b3", "c" * 40),                   # only the library changed: an earlier one
])
def test_the_train_tags_nothing_until_pro_is_ready(monkeypatch, tags, commit):
    state, asked = ["pending"], []

    def status(sha, channel):
        asked.append((sha, channel))
        return state[0], ""

    monkeypatch.setattr(release, "run", lambda cmd, **_: argparse.Namespace(stdout=tags, ok=True))
    monkeypatch.setattr(release, "browser_commit", lambda root=None: "c" * 40)
    monkeypatch.setattr(release, "pro_status", status)
    with pytest.raises(SystemExit):
        release.require_pro("b" * 40)
    state[0] = "success"
    release.require_pro("b" * 40)
    assert asked == [(commit, "stable")] * 2


def test_no_publishing_job_runs_before_pro_is_ready():
    """Every job that makes something public needs `pro` to have passed, itself or through a job that
    does; a library-only cut publishes no browser, so it has no Pro release to wait for."""
    jobs = yaml.safe_load((release.REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))["jobs"]
    for name in ("publish-browser", "promote-browser"):
        assert "pro" in jobs[name]["needs"], name
        assert "needs.pro.result == 'success'" in jobs[name]["if"], name
    for name in ("publish-pypi", "publish-npm"):
        assert "needs.plan.outputs.build_browser != 'true' || needs.publish-browser.result == 'success'" in jobs[name]["if"]
        assert "needs.promote-browser.result" in jobs[name]["if"], name


def test_the_gate_check_is_found_when_release_yml_runs_the_tests():
    assert is_gate_check("All tests passed")
    assert is_gate_check("tests / All tests passed")
    assert not is_gate_check("Not All tests passed")


def _git(repo, *args):
    import subprocess

    return subprocess.run(["git", "-c", "user.email=ci@test", "-c", "user.name=ci", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def library_repo(tmp_path):
    """A repo whose last library release, v0.5.7b1, is tagged on HEAD."""
    for rel in ("packages/camoucat/pypi/pyproject.toml", "packages/camoucat/npm/index.js",
                "packages/camoucat/pypi/camoucat/sync_api.py", "packages/camoufox/npm/index.js", "README.md",
                "docs/a.md", "browser/patches/a.patch", "browser/upstream.sh"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("a\n")
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "released")
    _git(tmp_path, "tag", "v0.5.7b1")
    return tmp_path


@pytest.mark.parametrize("changed, publish", [
    ("docs/a.md", False),
    ("README.md", False),
    ("packages/camoufox/npm/index.js", False),
    ("packages/camoucat/pypi/pyproject.toml", True),  # e.g. a new driver pin
    ("packages/camoucat/npm/index.js", True),
    ("packages/camoucat/pypi/camoucat/sync_api.py", True),
    ("browser/patches/a.patch", True),  # a new browser means a new pin
])
def test_a_library_prerelease_is_published_only_when_what_it_ships_changed(library_repo, changed, publish):
    (library_repo / changed).write_text("b\n")
    _git(library_repo, "commit", "-qam", "change")
    assert library_changed(library_repo)[0] is publish


def test_the_first_library_prerelease_is_always_published(library_repo):
    _git(library_repo, "tag", "-d", "v0.5.7b1")
    assert library_changed(library_repo)[0] is True


def test_set_build_names_the_tags_release_in_the_working_tree_only(tmp_path, monkeypatch):
    shutil.copy(release.BROWSER_ROOT / "upstream.sh", tmp_path / "upstream.sh")
    monkeypatch.setattr(release, "BROWSER_ROOT", tmp_path)
    monkeypatch.setattr(release, "read_upstream_sh",
                        lambda: read_upstream_sh(tmp_path / "upstream.sh"))
    version = read_upstream_sh(tmp_path / "upstream.sh")["version"]

    release.cmd_set_build(argparse.Namespace(tag=f"v{version}-beta.77"))
    assert re.search(r"^release=beta\.77$", (tmp_path / "upstream.sh").read_text(), re.M)
    with pytest.raises(SystemExit):
        release.cmd_set_build(argparse.Namespace(tag="v1.0-beta.78"))  # another Firefox


def _copy_browser_inputs(tmp_path):
    root = tmp_path / "repo"
    for name in browser_inputs.BROWSER_DIRS:
        if (browser_inputs.REPO_ROOT / name).is_dir():
            shutil.copytree(browser_inputs.REPO_ROOT / name, root / name)
    for name in browser_inputs.BROWSER_FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(browser_inputs.REPO_ROOT / name, root / name)
    return root


def test_the_source_digest_ignores_the_release_number_and_nothing_else(tmp_path):
    root = _copy_browser_inputs(tmp_path)
    before = browser_inputs.source_digest(root)
    up = root / "browser" / "upstream.sh"
    up.write_text(re.sub(r"^release=.*$", "release=beta.999", up.read_text(), flags=re.M))
    assert browser_inputs.source_digest(root) == before

    juggler = next((root / "browser" / "additions" / "juggler").rglob("*.js"))
    juggler.write_text(juggler.read_text() + "\n")
    assert browser_inputs.source_digest(root) != before, "a packaged resource is a browser source"

    up.write_text(up.read_text().replace("version=", "version=999", 1))
    assert browser_inputs.source_digest(root) != before


def _wrapper(tmp_path):
    root = tmp_path / "wrapper"
    for rel in ("README.md", f"{release.PYPI_DIR}/pyproject.toml", *release.PIN_PATHS, f"{release.NPM_DIR}/package.json"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(release.REPO_ROOT / rel, root / rel)
    (root / release.PYPI_DIR / "README.md").symlink_to("../../../README.md")
    return root


def test_stamp_writes_the_pin_and_every_version(tmp_path):
    root = _wrapper(tmp_path)
    release.stamp_checkout("v156.0.1-beta.33", "0.5.8b2", "0.5.8-beta.2", "daijro/camoucat", root)

    for rel in release.PIN_PATHS:  # the PyPI package's and the npm package's
        assert json.loads((root / rel).read_text()) == {
            "tag": "v156.0.1-beta.33", "repo": "daijro/camoucat", "repo_name": "Official",
            "version": "156.0.1", "build": "beta.33",
        }, rel
    assert 'version = "0.5.8b2"' in (root / release.PYPI_DIR / "pyproject.toml").read_text()
    pkg = json.loads((root / release.NPM_DIR / "package.json").read_text())
    assert pkg["version"] == "0.5.8-beta.2"
    # The README is a link in the checkout, which an sdist would ship broken.
    readme = root / release.PYPI_DIR / "README.md"
    assert not readme.is_symlink() and readme.read_bytes() == (root / "README.md").read_bytes()
    # Only the wrapper's own version moves; the camoucore pin stays exact.
    assert release.driver_version(root) == release.driver_version()


def test_stamp_names_the_repository_that_publishes(tmp_path):
    """npm refuses a package whose repository.url is not the repository its
    provenance names, so a release after a rename publishes nothing (0.5.10)."""
    root = _wrapper(tmp_path)
    release.stamp_checkout("v156.0.1-beta.33", "0.5.8", "0.5.8", "someone/renamed", root)
    pkg = json.loads((root / release.NPM_DIR / "package.json").read_text())
    assert pkg["repository"]["url"] == "git+https://github.com/someone/renamed.git"


def test_stamp_takes_both_versions_or_neither():
    with pytest.raises(SystemExit):
        release.cmd_stamp(argparse.Namespace(browser_tag="v156.0.1-beta.33", py_version="0.5.8",
                                             npm_version=None))


def test_the_pin_and_the_driver_agree_on_its_format(tmp_path):
    """What stamp writes is what the installed driver's loader reads."""
    browser_pin = pytest.importorskip("camoucat.browser_pin")
    root = _wrapper(tmp_path)
    release.stamp_checkout("v156.0.1-beta.33", "0.5.8", "0.5.8", "daijro/camoucat", root)
    pin = browser_pin.load_pin(root / release.PIN_PATHS[0])
    assert (pin.repo_name, pin.version, pin.build, pin.tag) == \
        ("official", "156.0.1", "beta.33", "v156.0.1-beta.33")


def test_the_checked_in_wrapper_is_unpinned_and_pins_one_exact_camoucore():
    for rel in release.PIN_PATHS:
        assert json.loads((release.REPO_ROOT / rel).read_text()) == {}, f"{rel} is stamped only by a release"
    assert re.fullmatch(r"\d+\.\d+\.\d+(-beta\.\d+)?", release.driver_version())
    # Both extras' lines name camoucore itself, not a renamed or second package.
    pyproject = release.PYPROJECT.read_text()
    assert re.findall(r'"(camoucore[^"=]*)==', pyproject) == ["camoucore", "camoucore[geoip]"]


@pytest.mark.parametrize("py, npm, why", [
    ('"camoucore>=0.6.0"', "0.6.0", "only ==X.Y.Z"),
    ('"camoucore==0.6.0"', "^0.6.0", "only an exact"),
    ('"camoucore==0.6.1"', "0.6.0", "pin one version"),
])
def test_a_loose_or_split_camoucore_pin_is_refused(tmp_path, py, npm, why):
    root = _wrapper(tmp_path)
    text = (root / release.PYPI_DIR / "pyproject.toml").read_text()
    (root / release.PYPI_DIR / "pyproject.toml").write_text(re.sub(r'"camoucore==[^"]+"', py, text, count=1))
    pkg = json.loads((root / release.NPM_DIR / "package.json").read_text())
    pkg["dependencies"]["camoucore"] = npm
    (root / release.NPM_DIR / "package.json").write_text(json.dumps(pkg))
    with pytest.raises(ValueError, match=why):
        release.driver_version(root)


def test_the_two_browser_pins_must_agree(tmp_path):
    root = _wrapper(tmp_path)
    (root / release.PIN_PATHS[1]).write_text('{"tag": "v1"}\n')
    with pytest.raises(ValueError, match="differ"):
        release.driver_version(root)


def test_the_npm_wrapper_keeps_playwright_core_a_peer(tmp_path):
    root = _wrapper(tmp_path)
    pkg = json.loads((root / release.NPM_DIR / "package.json").read_text())
    del pkg["peerDependencies"]
    (root / release.NPM_DIR / "package.json").write_text(json.dumps(pkg))
    with pytest.raises(ValueError, match="playwright-core"):
        release.driver_version(root)


def test_no_wrapper_is_published_against_an_unreleased_driver(tmp_path):
    root = _wrapper(tmp_path)
    (root / "ci").mkdir()
    assert release.wrapper_blocker(root, published=lambda v: []) is None
    assert "not published on npm" in release.wrapper_blocker(root, published=lambda v: ["npm"])
    (root / "ci" / "driver-ref").write_text("# a comment\nsome-branch\n")
    assert "ci/driver-ref names camoucore some-branch" in release.wrapper_blocker(root, published=lambda v: [])
    (root / "ci" / "driver-ref").write_text("# only a comment\n")
    assert release.wrapper_blocker(root, published=lambda v: []) is None


# The jobs each kind of run skips by design, and the jobs it must reach: a cut
# (a dispatch on main), a promotion (a stable tag, pushed or dispatched on), and
# the train, which hands its promotion to a run on the tag and then cuts.
PUBLISHING = {"build-library", "promote-browser", "publish-pypi", "publish-npm"}
CHANNELS = {
    "prerelease": ({"promote-browser", "hand-off", "cut"},
                   {"build-browser", "pro", "publish-browser", "build-library", "publish-pypi",
                    "publish-npm", "tag-library"}),
    "stable": ({"tests", "build-browser", "publish-browser", "tag-library", "hand-off", "cut"},
               {"plan", "pro", *PUBLISHING}),
    "train": ({"tests", "build-browser", "pro", "publish-browser", "tag-library", *PUBLISHING},
              {"plan", "hand-off", "cut"}),
}


@pytest.mark.parametrize("channel", CHANNELS)
def test_no_job_a_channel_needs_is_skipped_by_a_job_it_skips(channel):
    """A job whose `if` has no status function gets an implicit success(), which
    is false when any job upstream of it -- not only its direct needs -- was
    skipped. The first prerelease published to PyPI and skipped npm that way:
    promote-browser, skipped on every push, sits upstream of publish-npm."""
    jobs = yaml.safe_load((release.REPO_ROOT / ".github/workflows/release.yml")
                          .read_text(encoding="utf-8"))["jobs"]

    def needs(name):
        n = jobs[name].get("needs", [])
        return [n] if isinstance(n, str) else n

    def upstream(name):
        seen = set()
        stack = list(needs(name))
        while stack:
            job = stack.pop()
            if job not in seen:
                seen.add(job)
                stack.extend(needs(job))
        return seen

    skipped, required = CHANNELS[channel]
    unguarded = [
        name for name in sorted(required)
        if upstream(name) & skipped
        and not re.search(r"!cancelled\(\)|always\(\)", str(jobs[name].get("if", "")))
    ]
    assert not unguarded, f"{channel}: skipped by an upstream job it does not need: {unguarded}"


def test_npm_publish_is_given_a_local_path():
    """npm reads `dir/file.tgz` as a GitHub owner/repo and tries to clone it; the
    first npm publish failed that way. A local tarball needs `./` or `/`."""
    jobs = yaml.safe_load((release.REPO_ROOT / ".github/workflows/release.yml")
                          .read_text(encoding="utf-8"))["jobs"]
    runs = [step["run"] for job in jobs.values() for step in job.get("steps", [])
            if "npm publish" in step.get("run", "")]
    assert runs
    for run in runs:
        target = re.search(r"npm publish\s+(\S+)", run).group(1)
        assert target.startswith(("./", "/")), f"not a local path to npm: {target}"


def _wheel(tmp_path, version, body=b"print('hi')\n"):
    import zipfile

    path = tmp_path / f"camoucat-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("camoucat/__init__.py", body)
        z.writestr(f"camoucat-{version}.dist-info/METADATA", f"Name: camoucat\nVersion: {version}\n")
        z.writestr(f"camoucat-{version}.dist-info/RECORD", f"camoucat/__init__.py,sha256={version}\n")
    return path


def _tarball(tmp_path, version, body=b"export {};\n"):
    import io
    import tarfile

    path = tmp_path / f"camoucat-camoucat-{version}.tgz"
    with tarfile.open(path, "w:gz") as t:
        for name, data in {"package/package.json": f'{{"version": "{version}"}}'.encode(),
                           "package/dist/index.js": body}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return path


def test_the_newest_published_version_orders_prereleases_below_their_release():
    assert release.newest_version(["0.5.6", "0.5.7b1", "0.5.7b10", "0.5.7b2"], release._PY_VERSION) == "0.5.7b10"
    assert release.newest_version(["0.5.7b3", "0.5.7"], release._PY_VERSION) == "0.5.7"
    assert release.newest_version(["0.5.6", "0.5.7-beta.2", "0.1.19"], release._NPM_VERSION) == "0.5.7-beta.2"
    assert release.newest_version([], release._NPM_VERSION) is None


@pytest.mark.parametrize("build", [_wheel, _tarball])
def test_a_package_that_differs_only_in_its_version_is_not_new(tmp_path, build):
    (tmp_path / "old").mkdir()
    (tmp_path / "new").mkdir()
    old = build(tmp_path / "old", "0.5.7b2" if build is _wheel else "0.5.7-beta.2")
    new = build(tmp_path / "new", "0.5.7b3" if build is _wheel else "0.5.7-beta.3")
    changed = build(tmp_path / "new", "0.5.7b4" if build is _wheel else "0.5.7-beta.4", body=b"changed\n")
    spelling = release._PY_VERSION if build is _wheel else release._NPM_VERSION
    published = ["0.5.6", "0.5.7b2"] if build is _wheel else ["0.5.6", "0.5.7-beta.2"]

    def fetch(version, dest):
        assert version == published[-1], "compared with the newest published version"
        return old

    ver = lambda p: p.name.split("-")[1] if build is _wheel else p.name[len("camoucat-camoucat-"):-4]  # noqa: E731
    assert release.changed_since_published(new, ver(new), published, spelling, fetch, "x")[0] is False
    is_new, why = release.changed_since_published(changed, ver(changed), published, spelling, fetch, "x")
    assert is_new and ("__init__.py" in why or "index.js" in why), why
    assert release.changed_since_published(new, ver(new), [], spelling, fetch, "x")[0] is True


def test_each_registry_is_published_only_when_its_own_package_changed():
    jobs = yaml.safe_load((release.REPO_ROOT / ".github/workflows/release.yml")
                          .read_text(encoding="utf-8"))["jobs"]
    assert "outputs.publish_pypi == 'true'" in jobs["publish-pypi"]["if"]
    assert "outputs.publish_npm == 'true'" in jobs["publish-npm"]["if"]
    # npm must not depend on PyPI having published: an npm-only change skips PyPI.
    assert "needs.publish-pypi.result == 'skipped'" in jobs["publish-npm"]["if"]
    action = yaml.safe_load((release.REPO_ROOT / ".github/actions/wrapper/action.yml").read_text(encoding="utf-8"))
    diff = [s["run"] for s in action["runs"]["steps"] if "ci.release lib-diff" in s.get("run", "")]
    assert diff
    assert any(s.get("uses") == "./.github/actions/wrapper" for s in jobs["build-library"]["steps"])


def test_every_job_needs_the_jobs_it_reads():
    """GitHub reads needs.<job> of a job not in `needs` as empty, so a job that
    forgot one runs with a blank value instead of failing (an npm publish with
    --tag "")."""
    for workflow in sorted((release.REPO_ROOT / ".github/workflows").glob("*.yml")):
        for name, job in (yaml.safe_load(workflow.read_text(encoding="utf-8")).get("jobs") or {}).items():
            needs = job.get("needs", [])
            needs = {needs} if isinstance(needs, str) else set(needs)
            read = set(re.findall(r"\bneeds\.([\w-]+)", yaml.safe_dump(job)))
            assert read <= needs, f"{workflow.name}: {name} reads needs.{sorted(read - needs)} without needing it"


def test_the_manifest_declares_the_interface_browser_INTERFACE_names():
    interface = release.browser_interface()
    assert release.manifest("v1", "d", "0" * 40)["interface"] == interface


def test_the_installed_driver_accepts_the_interface_this_tree_builds():
    """A browser whose interface the driver CI tests with refuses is untestable (#835)."""
    version = pytest.importorskip("camoucat.__version__")
    c = version.CONSTRAINTS
    assert c.MIN_INTERFACE <= release.browser_interface() <= c.INTERFACE


def test_a_cut_skips_the_tests_main_already_passed():
    jobs = yaml.safe_load((release.REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))["jobs"]
    assert "needs.tested.outputs.passed != 'true'" in jobs["tests"]["if"]
    assert "needs.tested.outputs.passed == 'true'" in jobs["plan"]["if"]


def test_tested_reads_the_gate_on_the_commit(monkeypatch):
    checks = {"check_runs": [{"name": "All tests passed", "conclusion": "success"}]}
    monkeypatch.setattr(release, "http_json", lambda url, **_: checks)
    assert release.gate_passed("a" * 40)
    checks["check_runs"][0]["conclusion"] = "failure"
    assert not release.gate_passed("a" * 40)


def test_the_camoufox_packages_install_the_latest_camoucat():
    """packages/camoufox is published once and left, so it must not hold camoucat at a
    release, and both packages must be one version that npm's ^0.5.x takes."""
    import tomllib

    old = release.REPO_ROOT / "packages" / "camoufox"
    project = tomllib.loads((old / "pypi/pyproject.toml").read_text(encoding="utf-8"))["project"]
    pkg = json.loads((old / "npm/package.json").read_text(encoding="utf-8"))
    floor = pkg["dependencies"]["camoucat"]
    assert re.fullmatch(r">=\d+\.\d+\.\d+", floor)
    assert pkg["dependencies"] == {"camoucat": floor}
    assert project["dependencies"] == [f"camoucat{floor}"]
    ours = tomllib.loads(release.PYPROJECT.read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    assert project["optional-dependencies"] == {extra: [f"camoucat[{extra}]{floor}"] for extra in ours}
    assert project["version"] == pkg["version"] and release.release_tuple(pkg["version"])[:2] == (0, 5)
    for copy, of in (("pypi/camoufox/__init__.py", "pypi/camoucat/__init__.py"),
                     ("pypi/camoufox/LICENSE", "pypi/camoucat/LICENSE"), ("npm/LICENSE", "npm/LICENSE")):
        assert (old / copy).read_bytes() == (old.parent / "camoucat" / of).read_bytes(), copy
