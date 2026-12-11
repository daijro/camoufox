"""Every CI `apt-get update` goes through ci/apt-update.sh, which drops the
hosted image's third-party sources first (a 403 from packages.microsoft.com
failed a test shard on 2026-12-11)."""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_no_workflow_or_action_runs_apt_get_update_directly():
    direct = [
        f"{path.relative_to(REPO)}:{lineno}"
        for path in sorted((REPO / ".github").rglob("*.yml"))
        for lineno, line in enumerate(path.read_text().splitlines(), 1)
        if re.search(r"\bapt(-get)? update\b", line)
    ]
    assert not direct, f"run `bash ci/apt-update.sh` instead of apt-get update: {direct}"


def test_the_helper_drops_only_third_party_sources_and_only_on_hosted_runners():
    script = (REPO / "ci" / "apt-update.sh").read_text()
    assert 'RUNNER_ENVIRONMENT:-}" = "github-hosted"' in script
    assert "ubuntu.sources | ubuntu*.list) ;;" in script
    assert script.rstrip().endswith('sudo apt-get update "$@"')
