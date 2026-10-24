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
`error` object. Supported actions are returned by `status` and currently
include selection and item reads, search, recent items, single and batch
updates, item creation, recoverable trash/restore, collection management, and
duplicate-candidate detection.

`selection.get` returns selected `items` and a `collections` array. The legacy
`collection` field contains the selected collection only when exactly one
collection is selected; otherwise it is `null`. Zotero 10 can select multiple
collections at once, so callers should use `collections` for the full selection.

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

Updates return both `before` and `after` objects. Refer to `skill/SKILL.md` for
field semantics and operational safety.

`items.update` takes up to 100 `{item, patch}` pairs. Every item reference and
patch is resolved and checked before any item is saved, so an invalid entry
changes nothing. If a save still fails partway, the error names the failing
index and the keys of the items already saved.

## Search modes

`items.search` accepts `mode`: `titleCreatorYear` (default), `fields` (all
fields and tags, including DOI, ISBN, URL, and Extra), or `everything` (also
full text and notes). Look up DOIs with `fields`.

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
