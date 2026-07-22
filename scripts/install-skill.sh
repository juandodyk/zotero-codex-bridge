#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
target_dir="${CODEX_SKILLS_DIR:-$HOME/.codex/skills}/zotero-direct"

mkdir -p "$target_dir/scripts"
install -m 644 "$project_dir/skill/SKILL.md" "$target_dir/SKILL.md"
install -m 755 "$project_dir/skill/scripts/zotero_bridge.py" "$target_dir/scripts/zotero_bridge.py"
echo "$target_dir"
