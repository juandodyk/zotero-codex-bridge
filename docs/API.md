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
