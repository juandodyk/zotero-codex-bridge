# Zotero Codex Bridge

Direct, authenticated access from coding agents (Codex and Claude Code) to
Zotero Desktop without UI automation. The repository contains:

- a Zotero 9–10 extension that registers `http://127.0.0.1:23119/codex/v1`;
- a Python CLI for stable, scriptable bridge operations;
- a `zotero-direct` agent skill that teaches agents to prefer the bridge over UI automation;
- build and skill-install scripts.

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

The XPI is written to `build/zotero-codex-bridge-0.2.4.xpi`. To install it,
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
