#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
codex_dir="${CODEX_SKILLS_DIR:-$HOME/.codex/skills}/zotero-direct"
claude_dir="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}/zotero-direct"

install_to() {
  local target_dir="$1"
  mkdir -p "$target_dir/scripts/zotero_pdf" "$target_dir/references" "$target_dir/docs"
  sed "s#~/.codex/skills/zotero-direct#${target_dir/#$HOME/\~}#g" "$project_dir/skill/SKILL.md" > "$target_dir/SKILL.md"
  chmod 644 "$target_dir/SKILL.md"
  install -m 755 "$project_dir/skill/scripts/zotero_bridge.py" "$target_dir/scripts/zotero_bridge.py"
  install -m 755 "$project_dir/skill/scripts/zotero_official_pdfs.py" "$target_dir/scripts/zotero_official_pdfs.py"
  install -m 755 "$project_dir/skill/scripts/zotero_tab_pdf.py" "$target_dir/scripts/zotero_tab_pdf.py"
  for source in "$project_dir/skill/scripts/zotero_pdf/"*.py "$project_dir/skill/scripts/zotero_pdf/"*.json; do
    install -m 644 "$source" "$target_dir/scripts/zotero_pdf/"
  done
  sed "s#~/.codex/skills/zotero-direct#${target_dir/#$HOME/\~}#g" "$project_dir/skill/references/pdf-downloads.md" > "$target_dir/references/pdf-downloads.md"
  chmod 644 "$target_dir/references/pdf-downloads.md"
  install -m 644 "$project_dir/docs/API.md" "$target_dir/docs/API.md"
  echo "$target_dir"
}

# The token stays at ~/.codex/zotero-bridge-token for both agents.
install_to "$codex_dir"
install_to "$claude_dir"
