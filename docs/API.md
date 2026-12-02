# Bridge API

Send JSON to `POST http://127.0.0.1:23119/codex/v1` with the local token in
`X-Codex-Zotero-Token`:

```json
{
  "action": "selection.get",
  "input": {}
}
```

Responses have `{ "ok": true, "action": "...", "result": ... }` or an
`error` object.

## Output size

Agents read these responses, so the bridge leaves out anything they rarely use.

**Complete records.** A complete record is Zotero's item JSON with `key` and
`itemType` first. It has no `version` and no empty `tags`, `collections`, or
`relations`. `libraryID` appears only for items outside the user library, and
`deleted: true` only for trashed items.

**Summaries.** List actions (`selection.get`, `items.search`, `items.recent`,
`items.find`, `duplicates.find`, `items.restore`) return summaries unless the
input has `"full": true`. A summary has `key`, `itemType`, `title`,
`creators` (the first three surnames, then "et al."), `date`, `DOI`,
`parentKey`, and the number of `attachments` and `notes`. Empty values are
omitted.

**Children.** With `"children": true`, `item.get` and `items.get` list
children as summaries: attachments show title, content type, link mode,
filename, and URL. Notes appear as 300-character plain-text previews with
`noteLength`. `"full": true` returns complete child records instead.

**Collections.** A collection is `{key, name, parentKey}`.

`selection.get` returns selected `items` and `collections`. With
`"children": true`, the selected items are complete records that include their
children.

## Find before importing

`items.find` takes any of `doi`, `isbn`, and `title`, and returns up to 20
top-level matches. Each match lists how it matched: `doi` (the DOI field),
`doi-mention` (the DOI appears in Extra or URL), `isbn` (ignoring hyphens),
`title` (the same words, ignoring case, accents, and punctuation), or
`title-similar` (at least 60% of the words in common). Exact matches come
first. Trashed items are skipped.

## Collections

`collections.list` returns the JSON list by default. With
`"format": "tree"`, it instead returns an indented `KEY Name` outline as a
string. The outline can be narrowed:

- `under` limits it to one collection's subtree.
- `depth` cuts it at a level and marks each cut collection with `[+N]`, the
  number of collections hidden below it.
- `match` lists the collections whose name contains the text, one per line,
  each with its full `Parent/Child` path.

The CLI uses the outline unless it is given `--flat`.

## Prepared item import

`item.importPrepared` accepts reviewed Zotero JSON, explicit collection
references, and up to ten PDF or EPUB attachments:

```json
{
  "action": "item.importPrepared",
  "input": {
    "data": {
      "itemType": "report",
      "title": "Example report",
      "creators": [
        {"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}
      ],
      "date": "2026",
      "url": "https://example.edu/report"
    },
    "collections": [{"key": "ABCD2345"}],
    "attachments": [
      {
        "path": "/absolute/path/report.pdf",
        "title": "Full Text PDF",
        "contentType": "application/pdf"
      }
    ]
  }
}
```

Each attachment must specify exactly one of `path` or `url`. Local paths must
be absolute. URL imports use Zotero's downloader and do not inherit cookies
from Chrome; for institutional access, download through an already-authorized
browser session and pass the resulting temporary file path.

The response contains the complete new `item` and summaries of its
`attachments` (title, content type, link mode, filename), enough to verify the
import without another request.

## Attach to an existing item

`item.attach` imports up to ten attachments, in the same format, under an
existing regular item. Omitting `item` means the single selected item:

```json
{
  "action": "item.attach",
  "input": {
    "item": { "key": "ABCD2345" },
    "attachments": [
      { "path": "/absolute/path/paper.pdf", "contentType": "application/pdf" }
    ]
  }
}
```

It returns the parent `item` and the new `attachments`. Notes, attachments,
annotations, and trashed items are rejected as parents. The parent is never
modified; if an attachment fails, the ones this request already added are moved
to the Trash.

## Show items in Zotero

`items.select` selects `items` (or a single `item`) in the main Zotero window,
like "Show in Library": it stays in the current collection when the items are
visible there and otherwise switches to their library. `"inLibraryRoot": true`
always switches to the library root. All items must be in one library. The
result lists the keys `selected` and `notSelected`, and the `collections` now
selected.

## Generate PDF bookmarks

`attachments.bookmark` requires the Lossless OCR extension (1.9.0 or later).
It uses an array of attachment or parent references, or the current selection
if `items` is omitted. Parent items expand to all eligible PDF attachments.

```json
{
  "action": "attachments.bookmark",
  "input": { "items": [{ "key": "ABCD2345" }], "apply": false }
}
```

A preview gives candidate IDs, nesting levels, and one-based physical PDF
pages. `apply: true` writes a verified outline into each existing attachment.
The result includes a status for each PDF. An existing outline is kept, and
an unresolved contents page returns `needs_review` without writing.
For one PDF, `choices: [{ "id": 1, "level": 1 }]` applies a reviewed subset
of the same preview’s candidates. An optional `title` corrects a bookmark
label before writing. In previews, `titleReview` marks a title with OCR
uncertainty and lists alternate readings when available. Candidate IDs
without a destination are rejected. The CLI uses a longer timeout for batches
that need OCR.

With Lossless OCR 1.9.4 or newer, `refresh: true` previews title updates to
existing bookmarks. Provide `apply: true` to write the proposed updates.
The outline hierarchy, destinations, and unmatched bookmarks are preserved.
The preview includes `changes` with the current and proposed titles and
`candidates` for title changes or OCR review.

## Rename attachment files

`attachments.rename` renames files from their parent's metadata, as Zotero's
"Rename File from Parent Metadata" does, using the library's file-renaming
template. `items` may name child attachments or regular items (meaning all of
their stored file attachments); omitting it uses the selected items. With
`"dryRun": true` nothing changes. Linked files, linked URLs, and web snapshots
are skipped; existing files are never overwritten (a numeric suffix is added
instead), and an attachment title that matched the old filename is reset.
Each result entry has `key`, `parentKey`, `oldName`, `newName`, and `status`:
`planned`, `renamed`, `unchanged`, `skipped`, or `failed` (with `reason`).
A dry run does not add suffixes, so two attachments of one item can show the
same `newName`; when applied, the second gets a suffix.
Notes and top-level attachments are rejected before anything is renamed.

## Item update patches

`item.update` accepts an optional item reference (omitting it means the single
selected item) and a patch:

```json
{
  "action": "item.update",
  "input": {
    "item": { "key": "ABCD2345", "libraryID": 1 },
    "patch": {
      "itemType": "report",
      "fields": { "title": "Correct title", "date": "2026" },
      "tagsAdd": ["reviewed"],
      "collectionsAdd": [{ "key": "EFGH5678" }]
    }
  }
}
```

Updates return `{key, changed}`, where `changed` maps each changed field to
`[old, new]`. With `"full": true`, they return complete `before` and `after`
records instead. Refer to `skill/SKILL.md` for
field semantics and operational safety.

`items.update` takes up to 100 `{item, patch}` pairs. Every item reference and
patch is resolved and checked before any item is saved, so an invalid entry
changes nothing. If a save still fails partway, the error names the failing
index and the keys of the items already saved.

## Search modes

`items.search` accepts `mode`: `titleCreatorYear` (default), `fields` (all
fields and tags, including DOI, ISBN, URL, and Extra), or `everything` (also
full text and notes). Look up DOIs with `fields`, or use `items.find`.
Without `query`, it lists top-level items, optionally filtered by `collection`
(add `"recursive": true` to include subcollections), `tag`, or `itemType`.

The result is `{total, items}`, sorted by modification date. Page through it
with `limit` (default 20) and `offset`. Matching notes, attachments, and
annotations are reported as the top-level item they belong to. That does not
happen with `"includeChildren": true` or when `itemType` is given.

`items.recent` lists recently modified top-level items, skipping trashed ones.
A paper counts as modified when one of its notes, attachments, or annotations
changes. With `"includeChildren": true`, it lists the changed children
themselves.

`duplicates.find` returns `{total, groups}`, with the same `limit` (default 20)
and `offset`.

## Trash

`items.trash` with explicit `items` trashes exactly those items. Without them,
it trashes the selected item only when exactly one item is selected.

## Startup readiness

Right after Zotero starts, library data is still loading. `status` always
answers immediately and reports `ready`. Every other action first waits for
item and collection data to load, as Zotero's own local API does. If loading
takes longer than 20 seconds, the request fails with HTTP 503 and error code
`not_ready`, and nothing is changed.

## Self-update

`bridge.update` takes `{"path": "/absolute/.../zotero-codex-bridge-<version>.xpi"}`
and installs that build over the running plugin through Firefox's
`AddonManager`, as the Plugins window does, without restarting Zotero. It
rejects XPIs for any other plugin ID and older versions; the same version is
accepted only with `"allowSameVersion": true`. The response arrives before the
swap (`"scheduled": true`); poll `status` until `bridgeVersion` changes. The
CLI's `self-update` command and `scripts/deploy.sh` do this.
