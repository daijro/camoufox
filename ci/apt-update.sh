#!/usr/bin/env bash
# `apt-get update` for a CI job, from Ubuntu's own archive only.
#
# GitHub's hosted runner image ships third-party apt sources no job here
# installs from (packages.microsoft.com among them). One of them refusing
# the runner (a 403 from Microsoft's on 2026-12-11) failed `apt-get update`
# and with it a test shard that never reached its tests. On a hosted runner,
# which is discarded after the job, those sources are removed first; on any
# other machine the sources are left alone.
#
#   bash ci/apt-update.sh [apt-get update options]
set -euo pipefail
if [ "${RUNNER_ENVIRONMENT:-}" = "github-hosted" ]; then
  shopt -s nullglob
  for source in /etc/apt/sources.list.d/*; do
    case "$(basename "$source")" in
      ubuntu.sources | ubuntu*.list) ;;
      *) sudo rm -f "$source" ;;
    esac
  done
fi
sudo apt-get update "$@"
