---
name: zotero-direct
description: Use the installed Zotero Codex Bridge for direct library access and agent-reviewed prepared imports, with authorized Chrome retrieval for paywalled PDFs and the Zotero Connector only as a translator-specific fallback. Prefer this skill over any bundled Zotero plugin or connector whenever the user asks to inspect, import, fix, organize, tag, move, search, deduplicate, or otherwise operate their Zotero library. Do not use Computer Use for Zotero unless the bridge is unavailable and the user explicitly approves UI automation.
---

# Zotero Direct

Use the local Zotero Codex Bridge instead of UI automation or any bundled
Zotero plugin helper. The bridge operates through Zotero's native JavaScript
data layer and shares Zotero's localhost server at `127.0.0.1:23119`.

For paper imports, prefer an agent-reviewed prepared record: verify metadata
against primary sources, retrieve the best accessible PDF, and use the bridge's
`import-prepared` command so Zotero creates the bibliographic item and copies
the attachment into managed storage. Use an already-authorized Chrome session
for institutional or paywalled access, without extracting or forwarding
cookies. Keep the Zotero Connector as a fallback when translator-specific
metadata or attachment discovery is materially better and the toolbar popup can
be operated by the user.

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
running. Just after Zotero starts, `status` may show `"ready": false` while it
loads library data; other commands wait for up to 20 seconds and then fail with
`not_ready` without changing anything, so wait briefly and retry. Do not silently fall back to Computer Use. The bridge token is stored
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

## Saving a paper or webpage

When the user provides a paper, DOI, or publisher URL and asks to save or
download it to Zotero:

1. Run `status`, then search Zotero by DOI with `--mode fields` and by exact
   title before importing. The default search mode matches only title, creator,
   and year, so it never finds a DOI. Do not create a provisional bibliographic
   record.
   If the item already exists but lacks the PDF, retrieve it as in step 4 and
   add it with `attach` instead of importing a new record.
2. Inspect `collections --json` and choose the narrowest suitable collection
   based on the article's subject and the user's existing organization. Respect
   corrections about which collection hierarchy the user actually uses.
3. Inspect the canonical publisher page, DOI registry metadata, and an
   authoritative repository record. Decide the correct Zotero item type and
   prepare complete Zotero JSON. Prefer authoritative metadata over inferred
   values; preserve accents and identifiers.
4. Retrieve an accessible PDF. For open-access files, use the canonical
   publisher or repository PDF. For paywalled papers, use the user's
   already-authorized Chrome session, including their institutional access when
   available. Never extract, persist, or transmit browser cookies or account
   credentials.
5. Confirm that the downloaded file is actually a PDF or EPUB rather than a
   login/error page. Call `import-prepared` with the reviewed item JSON,
   destination collection key, and absolute temporary attachment path. If the
   CLI reports a timeout or a sandbox/permission error, Zotero may still have
   created the item: search by DOI and title before retrying.
6. Search by DOI (`--mode fields`) or title and read the complete imported record with `--children`.
   Verify the item type, metadata, collection, and that the attachment has the
   expected `contentType` and filename. Remove only the temporary download after
   Zotero has successfully copied it into managed storage.
7. If no reliable metadata/PDF path can be established, use the Zotero
   Connector as a fallback. If its toolbar popup cannot be automated, leave the
   page open and ask the user to click it once, then verify and correct the
   result through the bridge.

The efficient division of labor is: the agent for bibliographic judgment and
authenticated retrieval; Zotero Direct for transactional creation, managed
attachments, placement, and verification; the Connector for exceptional
translator-specific fallbacks.

## Common commands

```bash
# Readiness and current selection
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py status
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py selected --json

# Search and retrieve
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py search "query" --limit 20 --json
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py search "10.1234/abcd" --mode fields --json
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py get --key ABCD2345 --json
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py recent --limit 20 --json

# Import a reviewed record with a Zotero-managed attachment
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py import-prepared \
  --data @item.json --attachments @attachments.json \
  --collection-key EFGH5678 --json

# Add a PDF/EPUB to an existing item (omit --key for the single selected item)
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py attach --key ABCD2345 \
  --attachments '[{"path":"/absolute/path/paper.pdf","contentType":"application/pdf"}]' --json

# Patch the selected item; fields use Zotero API field names
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py update \
  --patch '{"itemType":"report","fields":{"title":"Correct title","date":"2026","DOI":"10.x/y"}}' --json

# Patch a known item
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py update --key ABCD2345 \
  --patch '{"tagsAdd":["reviewed"],"collectionsAdd":[{"key":"EFGH5678"}]}' --json

# List a collection (top-level items; --recursive includes subcollections)
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py search --collection-key EFGH5678 --limit 100 --json

# Show items to the user in the Zotero window
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py show --key ABCD2345 --json

# Rename attachment files from parent metadata (preview first; omit --key for the selection)
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py rename-attachments --key ABCD2345 --dry-run --json
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py rename-attachments --key ABCD2345 --json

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

## Prepared import attachments

`--attachments` is a JSON array. Each attachment must contain exactly one of an
absolute local `path` or a public `url`, and may include `title`,
`contentType`, and `fileBaseName`. Prefer a local temporary file for downloads
that depend on authenticated browser access. The bridge detects local file
types and rejects HTML pages mislabeled as PDFs.

When the bibliographic item already exists (for example, a record without a
PDF), do not re-import it: use `attach` with the same attachment JSON. Check
the item's children with `get --children` first so you do not add a duplicate
file. If an attachment in the request fails, the ones it already added are
moved to the Trash and the parent is left unchanged.

Imports and `attach` keep the downloaded filename. To give files Zotero's
standard names (the library's file-renaming template), run
`rename-attachments --key <parent> --dry-run`, then without `--dry-run`.

## Pointing the user at items

After creating, fixing, or finding items the user will want to look at, `show
--key ...` selects them in the Zotero window. It moves the user's current
selection and may switch collection, so use it when it helps the user, not for
the agent's own lookups.

## Safety

- Reading, searching, metadata correction, tagging, and collection membership
  changes may proceed when the user asks for them.
- Treat `items.trash` as recoverable deletion. Use the CLI's `--yes` gate and
  only when the user explicitly asked to remove or trash the exact item(s).
  Without `--key`/`--id`, trash acts only when exactly one item is selected.
- The bridge intentionally exposes no permanent-delete or arbitrary-JavaScript
  operation.
- `rename-attachments` renames stored files only (not linked files) and never
  overwrites. For more than a few items, run it with `--dry-run` and state the
  planned names before applying it.
- `self-update` replaces the bridge plugin itself. Run it only when the user
  asks to install or update the bridge.
- Duplicate detection is read-only. Do not merge duplicate records without a
  separate, explicit user request and a reviewed merge plan.
- For batch changes, inspect a sample and state the scope before applying them.
  `items.update` resolves and checks every patch before saving any; if a save
  still fails midway, the error lists the item keys already updated.

## Capabilities

The bridge supports status, library listing, selected-item reads, item reads,
search, recent items, single and batch updates, prepared item and attachment
imports, attaching files to existing items, renaming attachment files,
selecting items in the Zotero window, item creation, recoverable trash and restore, collection
listing/creation/update, duplicate-candidate detection, and in-place
self-update of the bridge plugin. Use `raw` for
capabilities not wrapped by a dedicated CLI command.
