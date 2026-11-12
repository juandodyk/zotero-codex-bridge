# Publisher PDF downloads

`zpdf` = `python3 ~/.codex/skills/zotero-direct/scripts/zotero_official_pdfs.py`.
It opens publisher PDF links in the user's Chrome (institutional access, WashU
EZproxy) and attaches them to existing Zotero items. Output is one JSON line.

```bash
zpdf --key K --doi 10.1/x --attach --no-login-wait          # one paper
zpdf --key K --url https://pub/x.pdf --url https://pub/y.pdf --attach --no-login-wait
zpdf --manifest '[{"zotero_key":"K1","doi":"..."},{"zotero_key":"K2","pdf_urls":["..."]}]' --attach --no-login-wait
zpdf --manifest @jobs.json --dry-run                          # resolved URLs, no side effects
```

Job fields: `zotero_key` (required), `doi`, `pdf_urls`, `landing_url`,
`library_id`, `replace_attachments` (child PDF keys), `id` (defaults to the key).
Supply at least one of `doi`, `pdf_urls`, `landing_url`. One job per parent.

Result: `{"ok":true,"results":[{"id":"K","status":"attached","key":"NEWKEY"}]}`.
Statuses: `attached` (+`key`), `downloaded` (+`path`, without `--attach`),
`skipped-existing-pdf`, `failed` (+`error`), `not-run`. `report` (journal path)
appears only on failure.

Flags: `--add` (attach although a PDF exists), `--replace` (trash the listed
`replace_attachments` after the new PDF is confirmed), `--proxy washu` (known
off campus), `--only ID...`, `--timeout S` (per URL, default 45).

Runs can take minutes: run in the background or with a long shell timeout.
Reruns are safe and resume from the journal; never delete it.

| Exit / error | Do |
| --- | --- |
| `3`, `login_pending` | Ask the user to finish WashU SSO/Duo in the open Chrome tab, then rerun the same command. Never enter credentials. |
| `No publisher PDF link found` | Find the PDF link on the publisher page and pass `--url`. |
| `manifest DOI does not match` | Fix the key or DOI; don't guess. |
| `Import outcome is uncertain` | `zb get --key K --children`; if no new PDF and Zotero is idle, rerun with `--retry-uncertain --only ID`. |
| `Existing PDFs require explicit replace_attachments or --add` | Ask whether to add or replace. |
| Download timeout / non-PDF | Publisher access failed; tell the user rather than substituting a manuscript. |
