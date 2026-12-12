#!/usr/bin/env bash
# Generate the bundled uBlock Origin's selfie with the build's own browser
# (scripts/fetch-ubo.py seed): beside the build's addons/UBO/, which
# `fetch-ubo.py stage` put there, or into OUT, from which `fetch-ubo.py inject`
# adds it to every package of a release. Needs the camoufox driver and its
# fpgen model (.github/actions/driver and fpgen-model); on CI it installs the
# browser's runtime libraries.
#
#     browser/scripts/seed-ubo.sh <dir with camoufox-bin> [OUT]
set -euo pipefail

bin_dir="$1"

if [ -n "${CI:-}" ]; then
  sudo apt-get update -qq
  sudo apt-get install -y --no-install-recommends \
    libgtk-3-0 libasound2t64 libdbus-glib-1-2 libx11-xcb1 libxtst6
fi
python3 browser/scripts/fetch-ubo.py seed "$bin_dir/camoufox-bin" ${2:+--out "$2"}
