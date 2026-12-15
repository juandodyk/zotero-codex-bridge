# Zotero Codex Bridge

Lets coding agents (Claude Code, Codex) read and edit Juan's Zotero library
without UI automation, and download paywalled PDFs through WashU library access.

## How it runs

- **Zotero plugin** (`bootstrap.js`, `manifest.json`): serves
  `http://127.0.0.1:23119/codex/v1`. Every request needs the token from
  `~/.codex/zotero-bridge-token` (owner-only, outside the repo; `build.sh`
  injects it into the XPI in place of `__CODEX_BRIDGE_TOKEN__`). Actions are
  listed in `docs/API.md`.
- **Agent skill** `zotero-direct` (`skill/`): `SKILL.md`, the bridge CLI
  `zotero_bridge.py` (`zb`), the per-paper PDF saver `zotero_tab_pdf.py`
  (`ztab`, the default), and the batch downloader `zotero_official_pdfs.py` +
  `zotero_pdf/` (`zpdf`). Both use Juan's Chrome session (own tabs through
  `~/.local/bin/browse`, which keeps Chrome in the background) and WashU EZproxy.
- `scripts/install-skill.sh` copies `skill/` into `~/.codex/skills/zotero-direct`
  and `~/.claude/skills/zotero-direct` (`~/.claude_edu/skills/zotero-direct` is
  a symlink to the latter). `scripts/deploy.sh` builds the XPI and upgrades the
  running Zotero in place (`./scripts/build.sh` only builds).

## Rules

- Edit the repo, then run `scripts/install-skill.sh`. Never edit the installed
  copies: the next install overwrites them.
- Never commit the token or put it in the source.
- After changing the plugin, bump `manifest.json`'s version before
  `deploy.sh` (it refuses downgrades and same-version installs without
  `--allow-same-version`).
- Don't delete `~/.cache/zotero-codex-bridge/pdfs/report.json`: `zpdf`'s journal
  prevents duplicate attachments after interrupted imports.
- Checks: `python3 -m unittest discover -s tests -p 'test_*.py'`,
  `node --test tests/*.cjs`. Both are offline (no Chrome, no Zotero).

## Folders

- `docs/`: `API.md` (bridge actions, installed with the skill),
  `pdf-downloads.md` (maintainer doc for `zpdf`; agents read
  `skill/references/pdf-downloads.md`).
- `examples/`: sample `zpdf` manifest with placeholder keys.
- `icons/`: plugin icon (SVG source, 48 and 96 px PNGs).
- `build/`: XPI output (gitignored).
- `tests/`: Python and Node tests.
