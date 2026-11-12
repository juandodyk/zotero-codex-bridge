---
name: zotero-direct
description: Use for anything involving Zotero or the user's reference library (papers, citations, PDFs, collections). Prefer it over other Zotero plugins, connectors, or Computer Use.
---

# Zotero Direct

The Zotero Codex Bridge edits the library through Zotero's own data layer. Use
it instead of UI automation or any bundled Zotero helper. Below, `zb` stands for:

```bash
python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py
```

Output is compact JSON, so there is no need for `--json`. List commands return
one-line summaries (`key`, `itemType`, `title`, `creators`, `date`, `DOI`, and
attachment and note counts). Add `--full` to get complete records only when you
need fields that summaries leave out.

If a command fails because the bridge is unavailable, tell the user that
Zotero or the bridge is not running. Do not fall back to Computer Use. Just
after Zotero starts, commands can fail with `not_ready` without changing
anything; wait a moment and retry.

## Commands

```bash
zb selected                      # summaries of the selection; --children for complete records
zb find "10.1234/abcd"           # DOI, ISBN, or title, detected automatically
zb find --doi 10.1/x --title "Exact title"
zb search "query" [--mode fields|everything] [--collection-key K [--recursive]] [--tag T] [--limit 20 --offset 20]
zb get --key ABCD2345 [--children]   # one complete record; children are summaries
zb recent [--limit 20]               # top-level items, including ones whose notes or files changed
zb collections [--depth 2] [--under KEY] [--match text]   # "KEY Name" outline
zb update [--key K] --patch '{"fields":{"title":"Correct title"}}'   # without --key: the single selected item
zb import-prepared --data @item.json --attachments @attachments.json --collection-key K
zb attach [--key K] --attachments '[{"path":"/abs/paper.pdf"}]'
zb rename-attachments [--key K] --dry-run
zb show --key K [--key K2]           # select items in the Zotero window
zb duplicates [--limit 20]
zb trash --key K --yes / zb restore --key K
zb raw ACTION --input '{...}'        # any bridge action (docs/API.md)
```

`search` returns `{total, items}`. Its default mode matches title, creator,
and year. `--mode fields` also matches DOI, ISBN, URL, and Extra, and
`--mode everything` adds full text and notes. Notes and attachments that match
are reported as the item they belong to. Without a query, `search` lists a
collection, tag, or item type.

`find` returns matches labelled `doi` (the DOI field), `doi-mention` (DOI in
Extra or URL), `isbn`, `title` (same words), or `title-similar`.

## Editing items

1. For "the selected item" requests, run `selected` first. A singular edit
   requires exactly one selected item; never guess from the active collection.
2. Run `get` on the item before you write to it.
3. Check questionable metadata against a primary source.
4. Send the smallest patch you can. Keep the item key, attachments,
   annotations, collections, tags, relations, and citation key unless the user
   asks you to change them.
5. `update` returns `{key, changed: {field: [old, new]}}`. Summarize those
   changes for the user.

Patch keys:

- `itemType`
- `fields`, which takes Zotero field names (`null` clears a field)
- `creators`, a complete array
- `tags`, `tagsAdd`, `tagsRemove`
- `collections`, `collectionsAdd`, `collectionsRemove`, which accept
  collection keys
- `relations`
- `parentKey`, `inPublications`, `deleted`

For batches, use `raw items.update --input '{"updates":[{"item":{"key":K},"patch":{...}}]}'`.
It validates every patch before it saves any of them. If a save fails partway,
the error lists the keys that were already saved. Inspect a sample and state
the scope before you apply a batch.

## Saving a paper

1. Run `find` with the DOI, the title, or both. Do not create a provisional
   record. If the item exists without a PDF, get the PDF as in step 4 and add
   it with `attach` (or the downloader's `--attach`). Check `get --children` first so you don't attach a
   duplicate file.
2. Choose the narrowest suitable collection. Start with `collections --depth 2`,
   then use `--under KEY` or `--match` to go deeper. Respect what the user says
   about the hierarchy they actually use.
3. Prepare complete Zotero item JSON from the publisher page, the DOI registry,
   and an authoritative repository record. Choose the right item type, and keep
   accents and identifiers as they appear in the source.
4. Get the PDF:
   - For open access, use the publisher or repository PDF.
   - For a paywalled paper, use the PDF downloader
     ([references/pdf-downloads.md](references/pdf-downloads.md)). It uses the
     user's Chrome session, institutional access, and the WashU proxy, and
     attaches to an existing item: create the record with `import-prepared`
     and no attachments, then run it with `--key <new key> --doi ... --attach
     --no-login-wait`. If the user asks for the published version, don't
     substitute an author manuscript.
   - Never extract, store, or send cookies or credentials.
5. If the downloader attached the PDF, skip to checking the record. Otherwise
   check that the download is really a PDF or EPUB and not a login page. Then
   run `import-prepared` with the item JSON, the collection key, and an
   absolute temporary path. Its response contains the complete new record and
   its attachments: check the item type, metadata, collections, and the
   attachment's `contentType` and `filename`. Delete the temporary download
   only after the import succeeds.
6. If the import times out or hits a sandbox or permission error, Zotero may
   still have created the item. Run `find` again before you retry.
7. If you can't establish reliable metadata or a PDF, fall back to the Zotero
   Connector. If its toolbar popup can't be automated, leave the page open,
   ask the user to click it once, and then check and fix the result with `zb`.

Attachment JSON is an array of objects. Each object takes exactly one of an
absolute `path` or a public `url`, and may add `title`, `contentType`, and
`fileBaseName`. URL downloads do not use Chrome's cookies. Imports keep the
downloaded filename. To apply the library's naming template, run
`rename-attachments --key <parent> --dry-run`, then run it again without
`--dry-run`.

## Safety

- Reading, searching, fixing metadata, tagging, and changing collection
  membership may proceed when the user asks for them.
- `trash` is recoverable, but use it only when the user asked to remove those
  exact items. It requires `--yes`. Without `--key`, it acts only when exactly
  one item is selected.
- The bridge has no permanent-delete or arbitrary-JavaScript operation.
- `rename-attachments` renames stored files only and never overwrites a file.
  For more than a few items, show the user the `--dry-run` names first.
- `show` changes the user's selection. Use it to point the user at items, not
  for your own lookups.
- `duplicates` only reads. Merge records only when the user asks explicitly
  and has reviewed a merge plan.
- `self-update` replaces the bridge plugin. Run it only when the user asks to
  install or update the bridge.
