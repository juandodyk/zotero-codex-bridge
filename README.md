# Zotero Codex Bridge

Direct, authenticated access from coding agents (Codex and Claude Code) to
Zotero Desktop without UI automation. The repository contains:

- a Zotero 9–10 extension that registers `http://127.0.0.1:23119/codex/v1`;
- a Python CLI for stable, scriptable bridge operations;
- a `zotero-direct` agent skill that teaches agents to prefer the bridge over UI automation;
- build and skill-install scripts.
- a resumable publisher-PDF downloader that uses Chrome's institutional access
  and attaches files through the bridge.

## Security model

Every request requires a random token in `X-Codex-Zotero-Token`. The token is
stored outside this repository at `~/.codex/zotero-bridge-token` with owner-only
permissions and injected into the XPI at build time. The source tree contains
only the `__CODEX_BRIDGE_TOKEN__` placeholder.

The endpoint does not execute arbitrary JavaScript and does not expose a
permanent-delete operation. Zotero's own server also rejects non-local Host
headers and browser-origin requests.

## Build

```bash
./scripts/build.sh
```

The XPI is written to `build/zotero-codex-bridge-0.4.1.xpi`. To install it,
open Zotero and choose **Tools → Plugins → Tools for all plugins → Install
Plugin From File…**.

Once a version with `bridge.update` (0.2.3 or later) is installed, later
versions install into the running Zotero without a restart:

```bash
./scripts/deploy.sh          # build, then upgrade Zotero in place
./scripts/deploy.sh --allow-same-version   # reinstall without bumping the version
```

`deploy.sh` waits until Zotero reports the new version. The bridge accepts only
an XPI named `zotero-codex-bridge-<version>.xpi` that carries this plugin's own
ID, and refuses downgrades. Because anyone holding the token can now install a
new build of the plugin, the token is effectively permission to run code in
Zotero; keep it owner-only.

## Install the skill

```bash
./scripts/install-skill.sh
```

This installs the skill for both Codex (`~/.codex/skills`) and Claude Code
(`~/.claude/skills`), rewriting the CLI paths for each. Both share the token at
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
# Inspect the plan without opening Chrome, calling Zotero, or writing files.
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --dry-run

# One paper, no manifest file.
python3 skill/scripts/zotero_official_pdfs.py --key ABCD2345 --doi 10.1111/ajps.12358 --attach

# Download through existing Chrome and attach to the specified Zotero records.
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --attach

# Off campus: use WashU EZproxy and wait for your sign-in if needed.
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --attach --proxy washu
```

On macOS this needs only Python 3.11+ and Chrome. It opens direct publisher
links in the background, correlates the requested URL with Chrome's download
record, and never chooses an arbitrary recent PDF. Existing PDFs are skipped
unless additions or explicitly listed replacements are requested. The default
cache is `~/.cache/zotero-codex-bridge/pdfs`; reruns resume from an atomic
journal. Cookies and institutional credentials stay in Chrome.

The default `--proxy auto` tries direct access first and then WashU EZproxy if
needed. `--proxy washu` avoids that initial direct attempt off campus;
`--proxy off` disables automatic proxy routing. Hostnames use the same escaping
as the WashU proxy extension (`-` → `--`, then `.` → `-`), without double proxying.
If sign-in is needed, the helper brings its login tab forward, waits up to ten
minutes for you to complete SSO/Duo, then resumes the PDF in the same session.
Login checkpoints contain request hashes/tab IDs, never credentials or cookies.

There are data-driven endpoint rules for Wiley, Taylor & Francis, Chicago,
Springer/Palgrave, Nature, SAGE, and ACM, plus explicit URLs for other publishers.
Other DOI families can use public citation metadata discovery (including
Cambridge), or optional Playwright for session-based landing-page discovery.
Both use metadata and article-specific links. Endpoint rules
do not guarantee subscription access or bypass publisher access challenges.

See [PDF download documentation](docs/pdf-downloads.md) for the
manifest schema, installation, recovery, limitations, and extension points.
An [example manifest](examples/publisher-pdfs.json) uses placeholder Zotero keys;
replace them before attaching. `install-skill.sh` installs the downloader,
modules, rules, and references for both agents. No extension upgrade is needed.

For publishers that only work in a real tab (and ScienceDirect's click flow),
`skill/scripts/zotero_tab_pdf.py` opens one paper in a background Chrome tab,
follows the page's own PDF link, checks the PDF against the item's title, and
attaches it; it can also attach a PDF that is already open in a tab or on disk.
See `skill/references/pdf-downloads.md`.

## Checks

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
node --test tests/*.cjs
for script in scripts/*.sh; do bash -n "$script" || exit; done
```

Python downloader tests are offline and do not open Chrome or modify Zotero.
They exercise real SQLite download fixtures, interrupted-import checkpoints,
replacement recovery, cache integrity, publisher extraction, and CLI behavior.
