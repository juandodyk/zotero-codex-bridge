<img src="icons/icon.svg" alt="" width="96" align="right">

# Zotero Codex Bridge

Direct, authenticated access from coding agents (Codex and Claude Code) to
Zotero Desktop without UI automation. The repository contains:

- a Zotero 9–10 extension that registers `http://127.0.0.1:23119/codex/v1`;
- a Python CLI for stable, scriptable bridge operations;
- a `zotero-direct` agent skill that teaches agents to prefer the bridge over UI automation;
- build and skill-install scripts.
- a publisher-PDF saver that uses Chrome's institutional access and attaches
  files through the bridge.

## Reader sidebar: comments only

The plugin also hides annotations without a comment from the reader's left
panel; highlights stay on the page, and the selected annotation is always
listed so it can be commented on. The speech-bubble button in the reader
toolbar turns this on or off for all documents (on by default, remembered in
`extensions.zotero-codex-bridge.commentsOnly`). After an in-place plugin
upgrade, the button is missing from open documents until they are reopened.
The rule depends on Zotero's internal class names: see `ZCB_COMMENTS_CSS` in
`bootstrap.js` if a Zotero update breaks it.

## Security model

Every request requires a random token in `X-Codex-Zotero-Token`. The token is
stored outside this repository at `~/.codex/zotero-bridge-token` with owner-only
permissions. The published plugin reads that file at startup. Local development
builds embed the token and must be kept private.

The endpoint does not execute arbitrary JavaScript and does not expose a
permanent-delete operation. Zotero's own server also rejects non-local Host
headers and browser-origin requests.

## Build

```bash
./scripts/build.sh
```

The XPI is written to `build/zotero-codex-bridge-<version>.xpi`. To install it,
open Zotero and choose **Tools → Plugins → Tools for all plugins → Install
Plugin From File…**.

After the first install, new versions install into the running Zotero without
a restart:

```bash
./scripts/deploy.sh          # build, then upgrade Zotero in place
./scripts/deploy.sh --allow-same-version   # reinstall without bumping the version
```

`deploy.sh` waits until Zotero reports the new version. The bridge accepts only
an XPI named `zotero-codex-bridge-<version>.xpi` that carries this plugin's own
ID, and refuses downgrades. Because anyone holding the token can now install a
new build of the plugin, the token is effectively permission to run code in
Zotero; keep it owner-only.

## Zotero updates

Install the XPI from [GitHub Releases](https://github.com/juandodyk/zotero-codex-bridge/releases)
to use Zotero's built-in updater. Before the first install, create the token
file if it does not already exist.

```bash
mkdir -p ~/.codex
(umask 077; set -o noclobber; openssl rand -hex 32 > ~/.codex/zotero-bridge-token)
```

To publish a release, bump `manifest.json` and run `./scripts/build.sh --release`.
Upload the XPI from `build/release/` to the matching `v<version>` GitHub release,
then update `updates.json` with the version, download URL, and XPI SHA-256.

## Install the skill

```bash
./scripts/install-skill.sh
```

This installs the skill for Claude Code (`~/.claude/skills`) and Codex
(`~/.codex/skills`, unless `~/.agents/skills/zotero-direct` already links to the
Claude copy), rewriting the CLI paths for each. Both share the token at
`~/.codex/zotero-bridge-token`. Restart Codex, or start a new Claude Code
session, after first installing or changing the skill so it is rediscovered.

## CLI

```bash
python3 skill/scripts/zotero_bridge.py status
python3 skill/scripts/zotero_bridge.py selected --json
python3 skill/scripts/zotero_bridge.py search "trade policy" --json
python3 skill/scripts/zotero_bridge.py import-prepared \
  --data @item.json \
  --attachments @attachments.json \
  --collection-key SVVCIKZ3 \
  --json
```

See `skill/SKILL.md` for the full workflow and safety rules.

## Prepared imports

`import-prepared` creates a reviewed bibliographic record and optionally imports
PDF or EPUB attachments into Zotero-managed storage. Metadata discovery and
authenticated retrieval happen outside the bridge; the bridge receives only
the final Zotero item JSON and either an absolute local path or a public URL for
each attachment. This keeps browser session cookies and institutional
credentials out of Zotero and the bridge.

Example `attachments.json`:

```json
[
  {
    "path": "/absolute/path/to/paper.pdf",
    "title": "Full Text PDF",
    "contentType": "application/pdf"
  }
]
```

The bridge detects the local file type and rejects login pages or other HTML
mistaken for PDFs. If an attachment fails, the newly created parent is moved
to Zotero's Trash so the failed import remains recoverable.

To add files to an item that is already in the library, use `attach` with the
same attachment JSON:

```bash
python3 skill/scripts/zotero_bridge.py attach --key ABCD2345 \
  --attachments @attachments.json --json
```

## PDF bookmarks

With [Lossless OCR for Zotero 1.9.0 or newer](https://github.com/juandodyk/my-zotero-ocr/releases)
enabled, preview or add embedded bookmarks in a batch. The command takes PDF
attachment keys or parent keys. With no keys, it uses the current selection.

```sh
python3 skill/scripts/zotero_bridge.py bookmarks --key ABCD2345 --json
python3 skill/scripts/zotero_bridge.py bookmarks --key ABCD2345 --key EFGH6789 --apply
python3 skill/scripts/zotero_bridge.py bookmarks --key ABCD2345 --choices @choices.json --apply
```

The default is a read-only preview. For reviewed choices, use a single PDF
and a JSON list such as `[{"id":1,"level":1},{"id":3,"level":2}]` drawn from
its preview. `--apply` preserves the attachment key and any existing outline.

With Lossless OCR 1.9.4 or newer, add `--refresh` to preview title changes to
existing bookmarks. Add `--apply` after reviewing the changes. Refresh updates
uniquely matched titles and keeps the existing outline and destinations.

## Publisher PDFs through Chrome

```bash
# Fetch and attach PDFs for several items, through WashU library access.
python3 skill/scripts/zotero_tab_pdf.py --key ABCD2345 EFGH6789 --attach

# Download only, to a folder.
python3 skill/scripts/zotero_tab_pdf.py --key ABCD2345 --out ~/Desktop/pdfs
```

It needs macOS, Chrome with the browse extension connected
(`~/.local/bin/browse`), and `pdftotext`. For each item it
reads the DOI from Zotero and skips the item if it already has a PDF. It opens
the publisher's known PDF address (`skill/scripts/zotero_pdf/publishers.json`) or
the DOI's page through the WashU proxy in a background tab, follows the page's
own PDF link, and saves the PDF from the tab or from Chrome's download. It checks
the PDF against the item, then attaches it. Up to three tabs run at once, one
per publisher. When a WashU sign-in page asks you for something, it brings that
tab forward and waits for you. Cookies and credentials stay in Chrome.

Each PDF is sent under a name unique to its bytes and recorded in
`~/.cache/zotero-codex-bridge/imports.json` first, so a run interrupted mid-import
can tell whether it arrived and never imports it twice. Once confirmed, the file
is renamed with Zotero's own naming template. PDFs waiting to be attached (after
a download-only run or a stopped batch) are kept in
`~/.cache/zotero-codex-bridge/pending/` and used by the next run.

Modules in `skill/scripts/zotero_pdf/`: `saver.py` (the run: Zotero, tabs, imports),
`chrome_tabs.py` (tabs through browse and AppleScript, and the page reader `PROBE`),
`publishers.py` and `publishers.json` (where to look), `downloads.py` (Chrome's
download record, read-only), `identity.py` (PDF-to-item check), `proxy.py`,
`state.py`, `model.py`. The agent playbook, including ScienceDirect's manual
flow, is `skill/references/pdf-downloads.md`.

## Checks

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
node --test tests/*.cjs
for script in scripts/*.sh; do bash -n "$script" || exit; done
```

The tests are offline: they do not open Chrome or touch Zotero.
