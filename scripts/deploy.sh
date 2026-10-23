#!/usr/bin/env bash
# Build the plugin and upgrade the running Zotero in place, without a restart.
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
xpi="$("$project_dir/scripts/build.sh")"
python3 "$project_dir/skill/scripts/zotero_bridge.py" self-update "$xpi" "$@"
