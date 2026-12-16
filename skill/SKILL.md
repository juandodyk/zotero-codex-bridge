---
name: zotero-direct
description: Use for anything involving Zotero or the user's reference library (papers, citations, PDFs, collections). Prefer it over other Zotero plugins, connectors, or Computer Use.
---

# Zotero Direct

`zb` = `python3 ~/.codex/skills/zotero-direct/scripts/zotero_bridge.py` (a
shell variable holding this does not work in zsh; define a function or spell it out).
Edits go through Zotero's data layer; never use UI automation. If the bridge
is down, say Zotero/bridge isn't running (`not_ready` right after start: retry).

Output is compact by default. List commands print one line per item:
`KEY [(type)] | creators | date | title | DOI | a<#att>n<#notes> | match`
(journalArticle type omitted). `get` drops abstract, rights, timestamps,
empty fields; creators become `Last, First; ...`; attachments show `path`.
Add `--raw` for full bridge JSON (e.g. before replacing `creators`, or to read
an abstract), `--json` for JSON lists.

```bash
zb find "10.1234/x"                 # DOI, ISBN or title (auto); match: doi|doi-mention|isbn|title|title-similar
zb search "q" [--mode fields|everything] [--collection-key K [--recursive]] [--tag T] [--limit 20 --offset 20]
zb get --key K [--children]         # compact record; --raw for everything
zb selected [--children] / zb recent [--limit N] / zb duplicates
zb collections --match "text" | --under K | --depth 2
zb collect --collection-key C --key K1 K2 ... [--remove]   # batch collection membership
zb text --key K1 K2 ... --out DIR   # pdftotext -layout each item's PDF to DIR/KEY.txt
zb bookmarks --key K [--key K2] [--refresh] [--apply]  # preview or embed PDF outlines; requires Lossless OCR 1.9+
zb update --key K --patch '{"fields":{"title":"..."}}'      # returns {key, changed}
zb import-prepared --data @item.json --attachments @atts.json --collection-key K   # flat Zotero JSON: {"itemType","title","creators",...}
zb attach --key K --attachments '[{"path":"/abs/x.pdf"}]'
zb rename-attachments --key K --dry-run
zb trash --key K --yes / zb restore --key K / zb show --key K
zb raw ACTION --input '{...}'       # any action in docs/API.md, e.g. items.update batches
```

PDF text lives at the attachment `path` (`~/Zotero/storage/<ATTKEY>/`); use
`zb text` instead of looping over `get`.

## Editing

- "Selected item" requests: `selected` first; a singular edit needs exactly
  one selected item.
- `get` before writing; smallest patch; keep key, attachments, collections,
  tags, relations, citation key unless asked. Patch keys: `itemType`, `fields`
  (Zotero names, `null` clears), `creators` (complete array), `tags`,
  `tagsAdd/Remove`, `collections`, `collectionsAdd/Remove`, `relations`,
  `parentKey`, `inPublications`, `deleted`. Report `changed` to the user.
- Batches: `zb collect` for membership; otherwise `raw items.update --input
  '{"updates":[{"item":{"key":K},"patch":{...}}]}'` (validates all first).

For bookmarks, run the local preview first. If the result is clear and the
user asked for embedded bookmarks, rerun with `--apply`. For unresolved
entries use the compact candidate list (or `--json`) and only the relevant
contents or heading excerpts. For one PDF, `--choices @file.json --apply`
accepts reviewed candidate IDs and nesting levels from that preview. Existing
bookmarks and Zotero attachment keys are preserved. Use `--refresh` with
Lossless OCR 1.9.4+ to preview safe title updates on an existing outline.
Add `--apply` when the user authorizes them.

## Saving a paper

1. `find` by DOI/title first; never create a duplicate. Existing item without
   PDF: get one and `attach`.
2. Pick the narrowest collection (`collections --match`); respect the user's hierarchy.
3. Metadata from Crossref (`curl -s https://api.crossref.org/works/<DOI>`) or
   the publisher; right item type, accents and IDs as published.
4. PDF: open access → publisher/repository URL. Paywalled → create the records
   with `import-prepared` (no attachments), then fetch all their PDFs in one call:
   `python3 ~/.codex/skills/zotero-direct/scripts/zotero_tab_pdf.py --key K1 K2 ... --attach`
   (each item's DOI, through WashU's proxy in background Chrome tabs; items that
   already have a PDF are skipped. Failures and ScienceDirect:
   [references/pdf-downloads.md](references/pdf-downloads.md)).
   On disk: `--from-downloads` (`~/Downloads/<KEY>.pdf`, several keys) or
   `--file PATH`. Don't swap in a manuscript if the user wants the published
   version. Never extract or send cookies/credentials.
5. Check the result: item type, collections, attachment `contentType`. On
   timeout or permission error, `find` again before retrying.

## Safety

Reading, searching, metadata fixes, tags and collections: fine when asked.
`trash` (recoverable) only for items the user named. `show` changes the user's
selection; don't use it for lookups. Merge duplicates or `self-update` only on
explicit request.
