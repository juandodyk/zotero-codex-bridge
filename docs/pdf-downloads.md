# Publisher PDF downloads

Maintainer and user documentation. Agents get the short version in
`skill/references/pdf-downloads.md`.

Use this helper for automated downloads through university subscriptions and
for adding publisher PDFs to existing Zotero items. It handles retrieval and
attachments, not bibliographic discovery or creation of parent records. Run
`find` first, as in the main skill. Publisher downloads are not replaced with
repository manuscripts. There is no extra publication-version/content check:
the helper checks file type/completion and leaves metadata unchanged.

## Quick start

From the bridge project:

```bash
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --dry-run
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --attach

# Off campus: avoid the initial direct-access attempt.
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --attach --proxy washu
```

After `scripts/install-skill.sh`, the installed entrypoint is:

```bash
python3 ~/.codex/skills/zotero-direct/scripts/zotero_official_pdfs.py --manifest papers.json --attach
```

For Claude Code, use the corresponding `~/.claude/skills/zotero-direct` path.
The script imports the adjacent bridge client; it does not hardcode one agent's
skill installation or shell out for every bridge request. Bridge token/URL
environment overrides work as with the existing CLI.

Requirements: Python 3.11+, Zotero with the bridge running when using `--attach`,
and Google Chrome. macOS's default backend has no additional Python dependencies.
Use campus access or the WashU proxy mode below. No browser settings,
extensions, or remote debugging need to be changed. Only optional automation
profiles have their PDF-viewer preference changed. Native proxy-tab observation
uses Chrome's Apple Events interface; if macOS does not allow it, a fallback
still waits for the URL-matched download without changing security settings.

Omit `--attach` to download only; Zotero is not contacted. `--dry-run` validates
the entire manifest and prints its plan without any browser, bridge, or cache
side effects. Example keys such as `EXAMPLE1` are placeholders, not real items.

## Manifest

```json
{
  "version": 1,
  "jobs": [
    {
      "id": "curran2015",
      "zotero_key": "ABCD2345",
      "doi": "10.1080/09692290.2015.1014927"
    }
  ]
}
```

Fields:

| Field | Meaning |
| --- | --- |
| `id` | Required unique, filename-safe identifier, 1–80 characters. Legacy `citekey` is an alias. It does not change the Zotero citation key. |
| `zotero_key` | Required eight-character key of the existing parent item. |
| `library_id` | Optional positive Zotero library ID for group libraries. Every bridge read/write carries it. |
| `doi` | DOI or DOI URL; used for publisher rules and checked against the parent's DOI when both are present. |
| `pdf_urls` | Optional ordered list of direct publisher links. Overrides DOI rules. Alternatives are tried once each. |
| `landing_url` | Optional publisher landing page for Playwright discovery; otherwise uses the DOI URL. |
| `replace_attachments` | Optional list of exact child PDF keys to trash, only with `--attach --replace`. |
| `expected_filename` | Optional basename/glob used **only if Chrome's download records cannot be read**. Keep it narrow. |

Supply at least one of `doi`, `pdf_urls`, or `landing_url`. `id` defaults to
`zotero_key`. `--manifest` takes a path, `@path`, or inline JSON (a job object,
a job list, or `{"jobs": [...]}`; `version` is optional). For one paper, skip
the manifest: `--key ABCD2345 --doi 10.1234/x` (add `--url` repeatedly for
explicit PDF links, `--library-id` for a group library). Unknown fields, duplicate IDs/parents, invalid URLs/keys,
embedded credentials, and path-like IDs are rejected before downloads begin.
Keep multiple source URLs for a parent in one job. IDs need not match citation
keys and no citation keys or parent metadata are changed.

## Browser behavior

### Existing Chrome: default on macOS

The helper opens the direct PDF URL with `open -g -a "Google Chrome"`. Chrome
uses its existing session, institutional cookies, and campus network access.
The helper does not read cookies, credentials, or browser page history, does
not change your normal profile settings, and never closes your existing tabs.
Ordinary direct downloads generally do not leave an extra article/reader tab.
If the server returns a login/challenge page, Chrome may leave that page open;
direct mode times out with an actionable error. Proxy mode hands sign-in to
the user and waits as described below.

It reads only Chrome's download tables: the latest download ID before opening
the link, then new download rows whose URL chain contains the exact requested
URL. It waits for the matching download to finish before copying it into the
private cache. Downloads from unrelated tabs cannot be mistaken for this paper.
For proxied requests, the current/legacy WashU proxy hosts and original
publisher URL are equivalent only for that exact resource path/query. Two
matching download records are considered ambiguous and fail.

The profile is determined from Chrome's `Local State` last-used profile.
Override with `--chrome-history "/path/to/Profile 2/History"` if that is not the
profile receiving links. Normal read-only SQLite access is preferred; if
Chrome holds an exclusive rollback-journal lock, an immutable read-only snapshot
of the main file is used and transient read errors are retried. A locked WAL
database is not read with its WAL ignored. No database is copied or modified.

If download records are unavailable, an explicit `expected_filename` allows
watching `--downloads-dir` instead. Only new/changed matching files are eligible;
multiple matches fail, incomplete `.crdownload` files are not accepted, and
the selected file must stabilize and have PDF header/trailer bytes. This
fallback relies on the pattern you supply; avoid broad patterns such as `*`.
There is no automatic fallback to the newest arbitrary PDF.

For DOI families without an endpoint rule, the default backend first tries
public landing-page citation metadata using standard-library HTTP (no Chrome
cookies), with a 15-second timeout and 2 MiB response cap. The discovered PDF is
then downloaded in existing Chrome. This supports publishers with article IDs
in their PDF paths without hardcoding those IDs. If public metadata is blocked
or depends on JavaScript/sign-in, supply `pdf_urls` or use Playwright discovery.

### Playwright Chrome: optional

```bash
python3 -m pip install playwright
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json \
  --browser playwright --attach
```

This launches installed Google Chrome in a separate persistent profile, not
your normal logged-in profile. No extra Chromium download is required. It is
useful for DOM/metadata discovery and download events; campus IP subscriptions
may work directly. Existing institutional cookies are **not** transferred to
this separate profile. Some publishers challenge automation profiles; in that
case use the default system backend and supply the direct PDF URL.

Discovery reads `citation_pdf_url`/`wkhealth_pdf_url` metadata and same-article
PDF links. It excludes unrelated reference PDFs and supplementary Cambridge
files. Wiley ePDF links become `/doi/pdfdirect/`; Taylor & Francis ePDF links
become `/doi/pdf/...?download=true`. It does not wait for or operate embedded
ePDF readers. PDF download events carry the browser's own session.

The automation profile is opened lazily: cached/skipped runs do not launch
Chrome. `--profile` must point to a dedicated automation directory. If the
profile is already open, the helper reports that instead of killing Chrome.
Sign-in, CAPTCHA, purchase, and access-grant prompts require normal user action;
the helper does not automate them or change browser security settings.

## WashU proxy and login sessions

`--proxy auto` is the default: try a direct download first, then retry through
WashU EZproxy if direct access fails. After a successful proxy download,
remaining jobs, and later runs within six hours, use the proxy immediately. This avoids guessing
your physical location or inspecting your network addresses. Use `--proxy washu`
when you know you are off campus, to avoid waiting for an initial failed direct
attempt. `--proxy off` disables automatic routing (explicit proxy URLs still
use their requested proxy and login handling).

The default suffix is `.libproxy.washu.edu`; `--proxy-suffix` accepts another
DNS suffix. The implementation matches the user's extension: first escape each
existing hostname hyphen as `--`, then turn dots into `-`, then append the
suffix. Paths, queries, ports, and fragments are preserved. Already-proxied
URLs are not wrapped again. WashU's legacy `.libproxy.wustl.edu` links and
redirects are recognized. Official publisher URLs, rather than proxy/auth URLs,
are saved as the Zotero attachment's provenance.

[WashU's official remote-access guidance](https://library.washu.edu/research-support/remote-resources/)
describes EZproxy with campus SSO and Duo. When the downloader sees a login
redirect, it:

1. Checkpoints the pending request and its own tab ID before prompting.
2. Brings that tab forward and asks you to complete SSO/Duo in Chrome.
3. Waits up to `--login-timeout 600` seconds; this is separate from `--timeout`.
4. Detects the return to the publisher and resumes the download in the same
   tab/session. A download automatically resumed by the proxy is accepted
   directly, without issuing a duplicate request.

It opens and navigates its own tab through the browse extension
(`~/.local/bin/browse`, tab group `zotero-pdf`), so Chrome stays in the
background; without browse it falls back to Chrome's scripting API, which brings
Chrome forward. It reads only its own tab's URL/loading state through Chrome's
scripting API; it does not inject JavaScript into normal Chrome or read login
form values.
Only tabs created by the helper are eligible for cleanup. A tab repurposed by
the user is retained. If scripting access is unavailable, the helper opens the
link normally, makes a single conditional sign-in prompt, and waits for the
URL-matched download; automatic return from SSO can still complete the request.

Session state lives at `~/.cache/zotero-codex-bridge/ezproxy-session.json`, scoped
to the backend, Chrome profile/history path, and proxy suffix. It contains a
request hash, owned-tab ID, download baseline, phase, and last-success timestamp.
No cookies, passwords, OAuth/SAML tokens, or login redirect URLs are exported
or stored in it. Authentication cookies stay in Chrome's real profile. A saved
`active` state is a hint about a previous download, not proof a login is still
valid; each new download observes its actual outcome and can request sign-in
again after session expiry.

If interrupted while waiting, rerun the same command. In normal Chrome it
reattaches to the pending tab and original download baseline, avoiding another
direct-access timeout or another login tab. If the PDF finished while the
script was stopped, it recovers that completed download. If you closed the
helper's tab, the next run creates a fresh one. An automation Chrome profile
retains its own cookies across runs but cannot keep a live page after its
browser context has been closed; the next run reopens the resource there.

`--no-login-wait` is available for unattended runs: open the login, checkpoint,
and exit with code `3` instead of blocking. Otherwise sign-in timeout also
returns `3` and stops later jobs, preserving normal Chrome's pending login tab.
Complete sign-in and rerun the same command to resume. Neither a completed
login nor elapsed time is treated as permission to enter credentials, accept
access grants, solve CAPTCHAs, or bypass browser security warnings.

## Replacements, idempotency, and recovery

Existing PDFs are skipped by default before opening Chrome. To deliberately add
another PDF, use `--attach --add`. To replace a known manuscript, put its exact
attachment key in `replace_attachments` and use:

```bash
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --attach --replace
```

The whole batch's target items and replacement relationships are checked before
any browser/library writes. New attachments are imported and confirmed under
the target parent before any old file is trashed. The helper never trashes a
parent, an unlisted sibling, or a file belonging to another parent. Cleanup can
resume after partial failure. Old annotations remain with the recoverable old
attachment in Zotero's Trash; they are not transferred to the new PDF.

Default output: `~/.cache/zotero-codex-bridge/pdfs`. Override with `--output`.
It contains cached PDFs, a lock file, and an atomic `report.json` journal.
The journal tracks job/source identity, file checksum, parent/library reference,
import intent, attachment key, cleanup phase, and errors. Cache files are reused
only with matching job identity and checksum. Source URLs in the journal/Zotero
omit session/signed query parameters while keeping common article identifiers.
No full-text/version analysis is performed.

One downloader run at a time is allowed, across output directories. Kernel-owned
locks release after crashes; there is no stale-lock-file cleanup to manage.
The journal is checkpointed **before** an attachment request and immediately
after its outcome. On restart, new child attachments are reconciled against the
saved filename and pre-import child keys. A lost success response therefore
does not cause another import. Successful reruns neither redownload nor reattach.

If an import times out and no unique new attachment can be confirmed, the run
stops further jobs. A pending import may still finish inside Zotero. Check the
parent with `zb get --key ABCD2345 --children` (add `--library-id` for a group),
wait for Zotero's pending work, and rerun the same manifest first. If no import
is pending and no attachment was created, explicitly request a scoped retry:

```bash
python3 skill/scripts/zotero_official_pdfs.py --manifest papers.json --attach \
  --retry-uncertain --only curran2015
```

Do not delete the journal to escape an uncertain import: that discards the
information needed to prevent duplicates. Changing a manifest while its import
is uncertain is rejected. If you intentionally removed a previously confirmed
attachment, inspect the library before deleting just that job's journal entry.
Source-URL matching and the default existing-PDF skip offer additional duplicate
protection if a cache was lost, but do not replace the journal's import record.

## Output

stdout is always a single compact JSON object; nothing else is printed unless
`--verbose` is given or the helper is waiting for sign-in. By default a run
groups job ids by status: `{"ok": bool, "attached": [ids], "downloaded": {id: path},
"skipped_existing_pdf": [ids], "failed": {id: error}, "not_run": [ids]}`; a
failure that needs sign-in ends in ` [login_pending]`. `--full` returns the
per-job list instead, `{"ok": bool, "results": [...]}`, adding `"report"` (the
journal path) only when something failed. Each result has `id` and `status`,
plus `path` for downloads, `key` for the new attachment, `error`, or
`login_pending`. A preflight error is
`{"ok": false, "error": "..."}`. `--dry-run` prints `{"jobs": [...]}` with the
resolved `urls` (proxied with `--proxy washu`), `discover: true` when no rule
applies, and `trash` for listed replacements.

## Operations and troubleshooting

Useful flags:

```bash
--only paper-a paper-b       # fail early on misspelled IDs
--verbose                   # progress on stderr (stdout is always one JSON line)
--pretty                    # indented JSON for people
--foreground                # make a normal Chrome download/sign-in page visible
--timeout 60                # bounded seconds per candidate, default 45
--max-mb 150                # acceptance/cache size limit, default 100 MB
--downloads-dir /path       # for explicit-filename fallback
--publisher-rules rules.json
--proxy auto                 # direct first, then WashU; default
--proxy washu                # go straight through WashU EZproxy
--proxy off                  # no automatic proxy routing
--login-timeout 900           # allow fifteen minutes for interactive sign-in
--no-login-wait               # checkpoint/exit 3 when login is needed
```

Exit codes: `0` all selected jobs completed or were safely skipped; `1` one or
more failures/not-run jobs (or runtime/preflight failure); `2` invalid CLI
arguments; `3` login still pending; `130` interrupted. Batch download failures
do not block unrelated jobs; pending logins and uncertain imports stop later
jobs. A proxy login handoff prompts once and waits; no credential-entry or
confirmation prompt is automated. Rerun to resume after fixing access/network issues.

| Symptom | Action |
| --- | --- |
| No endpoint rule/public citation metadata for a DOI | Supply `pdf_urls`, or use Playwright for publisher metadata discovery. |
| Download timeout | Check the publisher in normal Chrome, campus/VPN access, the receiving profile, Chrome's download prompt, and Downloads location. |
| Login/challenge HTML | Use existing Chrome, complete sign-in yourself, then rerun. Increasing the timeout does not grant access. |
| WashU sign-in required | Complete SSO/Duo in the helper's Chrome tab; it resumes automatically. Use `--login-timeout` for a longer wait. |
| Login wait expired / exit 3 | Complete sign-in in the retained normal Chrome tab, then rerun the same command. |
| Embedded PDF viewer instead of download | Use the actual publisher download endpoint, not `/epdf/`. Add a publisher rule if it is a recurring case. |
| History unavailable/locked WAL | Set the correct `--chrome-history`, supply a narrow `expected_filename`, or use Playwright download events. |
| Non-PDF/incomplete file | The server returned HTML or an unfinished file; no attachment was imported. |
| Parent DOI mismatch | Correct the manifest or review Zotero metadata; the helper does not guess the target. |
| Bridge unavailable/not ready | Start Zotero/the bridge and rerun; no UI fallback is attempted. |
| Previously attached PDF missing | Inspect Zotero before resetting that job's journal entry. The helper does not silently recreate a deliberately trashed attachment. |
| Cleanup failed | Rerun; the confirmed new attachment is reused and only unfinished listed cleanup is retried. |

## Maintaining and extending

Source of truth: `skill/scripts/zotero_pdf/` in the bridge repository. The
entrypoint is `skill/scripts/zotero_official_pdfs.py`.

| File | Responsibility |
| --- | --- |
| `model.py` | Manifest validation, job identity, URL/DOI handling. |
| `publishers.json` | DOI prefixes and direct endpoint templates. |
| `publishers.py` | Rule loading/overrides, reader normalization, article-specific HTML extraction. |
| `browser.py` | Existing Chrome/download-history correlation and optional Playwright backend. |
| `proxy.py` | Host rewriting, proxy routing, credential-free session checkpoints, login-wait state machine. |
| `chrome_tabs.py` | Own Chrome tabs: opened/navigated through browse, read/saved/closed through AppleScript; no injected JavaScript. |
| `state.py` | File checks, checksums, atomic journal, process locks. |
| `workflow.py` | Bridge adapter, imports, reconciliation, replacement cleanup. |
| `cli.py` | Arguments, preflight/batch behavior, output and exit codes. |

Add or fix an endpoint without editing workflow code. A custom rules file has
`version: 1` and `rules`; each rule needs a unique `name`, `doi_prefixes`, and
`pdf_urls` templates. Supported placeholders are `{doi}` and `{suffix}`. A
custom rule with the same name replaces that built-in rule; a new name adds a
rule. An empty `pdf_urls` list disables that named rule. For example:

```json
{
  "version": 1,
  "rules": [
    {
      "name": "Example Press",
      "doi_prefixes": ["10.9999/"],
      "pdf_urls": ["https://publisher.example/articles/{suffix}.pdf"]
    }
  ]
}
```

Rules cover endpoint patterns, not guaranteed publisher availability. Cambridge,
Elsevier, Oxford, IEEE, and publishers without a predictable DOI-based PDF path
can use explicit URLs or generic public/session-based citation metadata. Their
metadata availability and PDF download behavior vary; a public metadata lookup
does not provide subscription access. Do not add speculative
endpoints or broad reference-link scraping. When updating a rule, inspect a
publisher landing page/download request, add a focused regression fixture, and
perform a download-only smoke test. No browser automation is needed for unit
tests. Custom browser backends need `download(url, destination, job)`,
`discover(job)`, and `close()`; keep new auth/download mechanics out of workflow.

Run the Python and Node checks shown in the repository README, then
`scripts/install-skill.sh` to synchronize the installed agent copies. Installing
the helper does not build, deploy, or replace the Zotero extension.
