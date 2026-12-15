# Publisher PDF downloads

`ztab` = `python3 ~/.codex/skills/zotero-direct/scripts/zotero_tab_pdf.py`.
It prints one line per key, `KEY ok 0.6MB [via URL] attached ATT (title words found: 1.00)`
or `KEY FAILED: reason`. Before attaching, it checks the PDF against the item:
title words, or authors with the year or first page for garbled scans. Scans
with no text pass with a note; mention those to the user.

## Default: one call per paper (works for Oxford, AEA, JSTOR, Wiley, Annual Reviews, Chicago)

```bash
ztab --key K --open https://doi.org/<DOI> --proxy --attach
```

It opens a background tab in the user's Chrome through the WashU EZproxy and
waits for redirects. On an article page it follows the page's
`citation_pdf_url`. It also knows three other layouts: a PDF download form
(Annual Reviews and other Ingenta sites), a viewer page that wraps
`/doi/pdfdirect/<DOI>` (Wiley), and a plain `/doi/pdf/<DOI>` link (University
of Chicago Press). It follows at most two links. It saves the PDF and closes
the tab. Run one call at a time: overlapping calls fail. If it fails, it
reports where the tab landed:
- **`/abs/` or an article page** (often "after following" the PDF link): WashU
  lacks that volume, or the page uses a PDF link the script does not know.
  Check the saved page for its PDF link before concluding (a page that names
  the institution has access; add the pattern to `pdf_links` in the script).
  If access is missing, try JSTOR, if the journal is there:
  `ztab --key K --open "https://www.jstor.org/stable/pdf/<ID>.pdf?acceptTC=1" --proxy --attach`.
  The ID is the suffix of a `10.2307/` DOI. Otherwise search
  `www-jstor-org.libproxy.washu.edu/action/doBasicSearch?Query="<title>"` with
  browse: match `/stable/<ID>` in any `[href]`, not just `<a>`.
  JSTOR terms: the user accepts once.
- **Sign-in page** (the tab is left open): ask the user to finish WashU SSO and
  Duo, then rerun. Never enter credentials.
- **Verification or CAPTCHA**: stop and hand the paper to the user. Never retry
  or fake input.
- **ScienceDirect** (`10.1016/`) always bounces scripted tabs to the article
  page. Use the click flow below.

`--open` also takes a direct PDF URL. `ztab --tabs <URL prefix>` lists matching
open tabs, without query strings. `ztab --key K --tab-prefix <prefix> --attach`
saves a PDF that is already open; duplicates of one URL are fine.

## Batch downloader (`zpdf`)

`python3 ~/.codex/skills/zotero-direct/scripts/zotero_official_pdfs.py --manifest @jobs.json --attach --no-login-wait --proxy washu`
(`[{"zotero_key":K,"doi":D}|{"zotero_key":K,"pdf_urls":[..]}]`; or `--key K --doi D`).

Output groups ids by status:
`{"ok":..,"attached":[..],"failed":{id:error},"not_run":[..]}`. `--full` gives
one result per job. Run it in the background. Reruns resume from the journal
`~/.cache/zotero-codex-bridge/pdfs/report.json`; never delete it. Useful flags:
`--only ID..`, `--add`, `--timeout S`.

For a failed id, retry it with `ztab --open` first. Some errors need something
else:
- `login_pending` or exit 3: SSO, as above.
- `Import outcome is uncertain`: run `zb get --key K --children`; if there is
  no PDF, rerun with `--retry-uncertain --only ID`.
- `Existing PDFs require ...`: ask the user whether to add or replace.

DOI-prefix rules live in `scripts/zotero_pdf/publishers.json`. Templates take
`{doi}`, `{suffix}` and `{suffix_nodots}`.

## Click flow (ScienceDirect), with browse

1. Open `https://www-sciencedirect-com.libproxy.washu.edu/science/article/pii/<PII>/pdfft`.
   The PII is the DOI suffix without punctuation for old DOIs
   (`10.1016/0022-1996(94)90007-8` → `0022199694900078`). For `10.1016/j.*`
   DOIs, it is Crossref `message.alternative-id`.
2. On a verification page, stop (see above). Pace the papers: a check appeared
   after about 10 PDFs in a few minutes.
3. Save the PDF from the PDF tab (browse `execute`, in `page.evaluate`). Nothing leaves the page.
   ```js
   const b=await (await fetch(location.href)).blob();
   const h=String.fromCharCode(...new Uint8Array(await b.slice(0,5).arrayBuffer()));
   if(h==='%PDF-'){const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='KEY.pdf';document.body.appendChild(a);a.click();await new Promise(s=>setTimeout(s,2500));}
   [b.size,h]
   ```
   Then attach several at once:
   `ztab --key K1 K2 .. --from-downloads --attach --delete-source`.
4. Chrome saves only the first script download per site. Before a batch, ask
   the user to allow Automatic downloads for `pdf.sciencedirectassets.com`
   (Site settings → Additional permissions).
5. Fallback: the user presses download in each tab, then
   `ztab --key K --download-match <PII> --attach`.

Other in-page sources: on SSRN, `fetch('/sol3/Delivery.cfm?abstractid=<ID>')`
in a `papers.ssrn.com` tab; it needs Automatic downloads too. On IMF, use the
page's "Download PDF" link, fetched in the page. Any PDF already on disk:
`ztab --key K --file PATH --attach`.

## Notes

- If Claude Code's permission check blocks a bulk download, stop and tell the
  user. Do not split the batch to get around it.
- Check open tabs (`ztab --tabs`) before calling a paper unavailable. A failed
  run can leave the PDF open in a tab.
- Tabs are opened and navigated through the browse extension (`~/.local/bin/browse`,
  tab group `zotero-pdf`), so Chrome stays in the background; AppleScript only
  reads, saves and closes them. AppleScript's `make new tab` and `set URL`, and
  `open -g`, all bring Chrome to the front: they are only the fallback when browse
  is not connected. Only a sign-in brings Chrome forward on purpose.
