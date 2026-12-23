# Zotero Codex Bridge

Lets coding agents (Claude Code, Codex) read and edit Juan's Zotero library
without UI automation, and download paywalled PDFs through WashU library access.

## How it runs

- **Zotero plugin** (`bootstrap.js`, `manifest.json`): serves
  `http://127.0.0.1:23119/codex/v1`. Every request needs the token from
  `~/.codex/zotero-bridge-token` (owner-only, outside the repo). The published
  plugin reads it at startup. Actions are listed in `docs/API.md`.
- **Agent skill** `zotero-direct` (`skill/`): `SKILL.md`, the bridge CLI
  `zotero_bridge.py` (`zb`), and the PDF saver `zotero_tab_pdf.py` (`ztab`) with
  its modules in `zotero_pdf/`. `ztab` fetches PDFs for many items in one call
  through WashU EZproxy in Juan's Chrome (background tabs through
  `~/.local/bin/browse`), checks them against the items and attaches them.
  Agent playbook: `skill/references/pdf-downloads.md`.
- `scripts/install-skill.sh` copies `skill/` into `~/.claude/skills/zotero-direct`
  (tracked in Juan's skills repo). Codex and Claude Edu read that copy through
  symlinks in `~/.agents/skills` and `~/.claude_edu/skills`; without the first,
  the script also installs into `~/.codex/skills/zotero-direct`.
  `scripts/deploy.sh` builds the XPI and upgrades the running Zotero in place
  (`./scripts/build.sh` only builds).

## Rules

- Edit the repo, then run `scripts/install-skill.sh`. Never edit the installed
  copies: the next install overwrites them.
- Never commit the token or publish a local build. Use `build.sh --release`
  to package an XPI for GitHub Releases without embedding the token.
- After changing the plugin, bump `manifest.json`'s version before
  `deploy.sh` (it refuses downgrades and same-version installs without
  `--allow-same-version`).
- Don't delete `~/.cache/zotero-codex-bridge/imports.json` while it lists items:
  those imports were sent but never confirmed, and the entries prevent duplicates.
- Never make `ztab` get past a verification page or CAPTCHA, or ScienceDirect's
  check; never read cookies or credentials.
- Checks: `python3 -m unittest discover -s tests -p 'test_*.py'`,
  `node --test tests/*.cjs`. Both are offline (no Chrome, no Zotero).
  Changes to `ztab` also need a live check: download-only (`--out DIR`, plus
  `--add` for items that have PDFs) on a few publishers changes nothing in Zotero.

## Folders

- `docs/`: `API.md` (bridge actions, installed with the skill).
- `icons/`: plugin icon (SVG source, 48 and 96 px PNGs).
- `build/`: XPI output (gitignored).
- `tests/`: Python and Node tests.
