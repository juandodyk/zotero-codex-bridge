# Zotero Codex Bridge

Direct, authenticated access from Codex to Zotero Desktop without UI
automation. The repository contains:

- a Zotero 9 extension that registers `http://127.0.0.1:23119/codex/v1`;
- a Python CLI for stable, scriptable bridge operations;
- a Codex skill that teaches agents to prefer the bridge over UI automation;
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

The XPI is written to `build/zotero-codex-bridge-0.1.0.xpi`. To install it,
open Zotero and choose **Tools → Plugins → Tools for all plugins → Install
Plugin From File…**.

## Install the Codex skill

```bash
./scripts/install-skill.sh
```

Restart Codex after first installing or changing the skill so it is rediscovered.

## CLI

```bash
python3 skill/scripts/zotero_bridge.py status
python3 skill/scripts/zotero_bridge.py selected --json
python3 skill/scripts/zotero_bridge.py search "trade policy" --json
```

See `skill/SKILL.md` for the full workflow and safety rules.
