#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
codex_dir="${CODEX_SKILLS_DIR:-$HOME/.codex/skills}/zotero-direct"
claude_dir="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}/zotero-direct"

install_to() {
  local target_dir="$1"
  # Start the scripts from scratch so files removed from the repo don't linger.
  rm -rf "$target_dir/scripts"
  mkdir -p "$target_dir/scripts/zotero_pdf" "$target_dir/references" "$target_dir/docs"
  sed "s#~/.codex/skills/zotero-direct#${target_dir/#$HOME/\~}#g" "$project_dir/skill/SKILL.md" > "$target_dir/SKILL.md"
  chmod 644 "$target_dir/SKILL.md"
  install -m 755 "$project_dir/skill/scripts/zotero_bridge.py" "$target_dir/scripts/zotero_bridge.py"
  install -m 755 "$project_dir/skill/scripts/zotero_tab_pdf.py" "$target_dir/scripts/zotero_tab_pdf.py"
  for source in "$project_dir/skill/scripts/zotero_pdf/"*.py "$project_dir/skill/scripts/zotero_pdf/"*.json; do
    install -m 644 "$source" "$target_dir/scripts/zotero_pdf/"
  done
  for source in "$project_dir/skill/references/"*.md; do
    sed "s#~/.codex/skills/zotero-direct#${target_dir/#$HOME/\~}#g" "$source" > "$target_dir/references/${source##*/}"
    chmod 644 "$target_dir/references/${source##*/}"
  done
  install -m 644 "$project_dir/docs/API.md" "$target_dir/docs/API.md"
  echo "$target_dir"
}

# The token stays at ~/.codex/zotero-bridge-token for both agents.
install_to "$claude_dir"
# Codex also reads ~/.agents/skills: where that links to the Claude copy, a second one would shadow it.
if [[ -n "${CODEX_SKILLS_DIR:-}" || ! "$HOME/.agents/skills/zotero-direct" -ef "$claude_dir" ]]; then
  install_to "$codex_dir"
fi
