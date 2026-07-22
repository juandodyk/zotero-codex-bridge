---
name: zotero-direct
description: Use the installed Zotero Codex Bridge for direct, efficient access to Zotero Desktop selections and library edits. Prefer this skill over the bundled Zotero plugin whenever the user asks to inspect, fix, organize, tag, move, search, deduplicate, or otherwise operate their Zotero library. Do not use Computer Use for Zotero unless the bridge is unavailable and the user explicitly approves UI automation.
---

# Zotero Direct

Use the local Zotero Codex Bridge instead of UI automation or the bundled
Zotero plugin helper. The bridge operates through Zotero's native JavaScript
data layer and shares Zotero's localhost server at `127.0.0.1:23119`.

Companion CLI:

```bash
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py <command>
```

## Start every Zotero task

Run:

```bash
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py status
```

If it fails, report that the Zotero Codex Bridge or Zotero Desktop is not
running. Do not silently fall back to Computer Use. The bridge token is stored
locally with owner-only permissions and is loaded automatically by the CLI.

## Core workflow

1. For “selected item” requests, call `selected --json` first. Require exactly
   one selected item for a singular edit; never guess from the active collection.
2. Read the complete current record before writing.
3. Verify questionable bibliographic metadata against a primary source.
4. Submit the smallest patch needed. Preserve the item key, attachments,
   annotations, collections, tags, relations, and citation key unless the user
   explicitly asks to change them.
5. Verify the returned `after` object and summarize the fields changed.

## Common commands

```bash
# Readiness and current selection
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py status
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py selected --json

# Search and retrieve
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py search "query" --limit 20 --json
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py get --key ABCD2345 --json
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py recent --limit 20 --json

# Patch the selected item; fields use Zotero API field names
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py update \
  --patch '{"itemType":"report","fields":{"title":"Correct title","date":"2026","DOI":"10.x/y"}}' --json

# Patch a known item
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py update --key ABCD2345 \
  --patch '{"tagsAdd":["reviewed"],"collectionsAdd":[{"key":"EFGH5678"}]}' --json

# Collections and duplicate candidates
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py collections --json
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py duplicates --limit 25 --json

# Generic access for supported bridge actions
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py raw ACTION --input '{...}' --json
```

## Patch schema

Supported keys:

- `itemType`: Zotero item type, such as `journalArticle`, `report`, or `book`.
- `fields`: map of Zotero field names to values. Use `null` to clear a field.
- `creators`: complete Zotero creator array.
- `tags`, `tagsAdd`, `tagsRemove`.
- `collections`, `collectionsAdd`, `collectionsRemove`; collection additions and
  removals accept collection keys or `{key, libraryID}` references.
- `relations`: complete relations object.
- `parentKey`, `inPublications`, or `deleted`.

The bridge returns both `before` and `after` for updates.

## Safety

- Reading, searching, metadata correction, tagging, and collection membership
  changes may proceed when the user asks for them.
- Treat `items.trash` as recoverable deletion. Use the CLI's `--yes` gate and
  only when the user explicitly asked to remove or trash the exact item(s).
- The bridge intentionally exposes no permanent-delete or arbitrary-JavaScript
  operation.
- Duplicate detection is read-only. Do not merge duplicate records without a
  separate, explicit user request and a reviewed merge plan.
- For batch changes, inspect a sample and state the scope before applying them.

## Capabilities

The bridge supports status, library listing, selected-item reads, item reads,
search, recent items, single and batch updates, item creation, recoverable trash
and restore, collection listing/creation/update, and duplicate-candidate
detection. Use `raw` for capabilities not wrapped by a dedicated CLI command.
