#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
codex_dir="${CODEX_SKILLS_DIR:-$HOME/.codex/skills}/zotero-direct"
claude_dir="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}/zotero-direct"

install_to() {
  local target_dir="$1"
  mkdir -p "$target_dir/scripts"
  sed "s#~/.codex/skills/zotero-direct#${target_dir/#$HOME/\~}#g" "$project_dir/skill/SKILL.md" > "$target_dir/SKILL.md"
  chmod 644 "$target_dir/SKILL.md"
  install -m 755 "$project_dir/skill/scripts/zotero_bridge.py" "$target_dir/scripts/zotero_bridge.py"
  echo "$target_dir"
}

# The token stays at ~/.codex/zotero-bridge-token for both agents.
install_to "$codex_dir"
install_to "$claude_dir"
