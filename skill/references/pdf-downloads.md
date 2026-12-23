# Publisher PDF downloads

`ztab` = `python3 ~/.codex/skills/zotero-direct/scripts/zotero_tab_pdf.py`.

## Default: all papers in one call

```bash
ztab --key K1 K2 K3 --attach
```

For each item it reads the DOI from Zotero, skips the item if it already has a
PDF (`--add` to add another), and opens a background tab in the user's Chrome
through the WashU proxy. It tries the publisher's known PDF address
(`scripts/zotero_pdf/publishers.json`: Wiley, T&F, Chicago, Springer, Nature,
SAGE, ACM, NBER, PNAS, De Gruyter, JSTOR), then the DOI's article page, following
the page's own PDF link (citation metadata, Ingenta download forms, Wiley's
viewer, Atypon `/doi/pdf/` links, AMS `<article id>.pdf` links) and catching PDFs that Chrome downloads
instead of showing. It checks each PDF against its item (DOI, title words, or
authors with year or page) before attaching, then names the file as Zotero does.
Up to three tabs run at once, one per publisher (`--parallel N`). Chrome stays in
the background except for a sign-in.

It prints one line per key:
`KEY ok 0.6MB [via host] attached ATT (DOI found)`, `KEY skipped: already has a PDF (ATT)`,
`KEY FAILED: reason`, or `KEY not run: stopped (...)`. Mention `no text layer (scan)`
results to the user: those PDFs could not be checked. Without `--attach` it only
downloads (to `--out DIR`, else a cache that a later `--attach` run uses).
Only one `ztab` runs at a time; put every key in one call.

Other inputs: `--open URL` (one item: a given article page or PDF link, for an
item without a DOI or a wrong DOI; the item's DOI is then ignored), `--direct`
(no proxy), `--library-id N` (group library).

## When a paper fails

- **`no access: ... offers to sell the article`**: WashU lacks it at that publisher.
  Try JSTOR if the journal is there:
  `ztab --key K --open "https://www.jstor.org/stable/pdf/<ID>.pdf?acceptTC=1" --attach`.
  Find the ID by searching
  `www-jstor-org.libproxy.washu.edu/action/doBasicSearch?Query="<title>"` with
  browse: match `/stable/<ID>` in any `[href]`, not just `<a>`. JSTOR terms: the
  user accepts once.
- **`not a PDF; ended on ...`**: no subscription, or a PDF link the tool doesn't
  know. Never report missing access from this line alone: open the page (shown
  without the proxy; "through the WashU proxy" means it came with WashU's access)
  and look for the institution's name or an access label, then add the pattern to
  `PROBE` in `scripts/zotero_pdf/chrome_tabs.py` or a rule to `publishers.json`.
- **`... started a Chrome download that never appeared in Chrome's download
  record`**: the PDF probably downloaded; access is fine. Attach it with
  `--download-match <DOI>` or rerun.
- **`the WashU proxy sent an empty page for <host>`**: the proxy does not cover that
  site (it answers this way for any site it doesn't know, e.g. `journals.aom.org`).
  Nobody has to sign in. Try JSTOR as above, or `--direct` if the article is open access.
- **`WashU sign-on stopped at ...`**: sign-on hung twice on a page with nothing to
  fill in. Only that paper failed: rerun it.
- **WashU sign-in**: only when a page asks for something (sign-in form, account
  choice, Duo), the tool brings that tab forward, notifies the user and
  waits up to five minutes (`--login-timeout`), then goes on. If it times out
  (`exit 3`, tab left open), ask the user to finish SSO and Duo, then rerun the same
  command. Never enter credentials.
- **`verification page`** (CAPTCHA, bot check): the tab is left open and the batch
  stops. Hand the paper to the user. Never retry or fake input.
- **ScienceDirect** (`10.1016/`) bounces scripted tabs to a verification page, so
  the tool refuses it at once. Use the click flow below.
- **`does not look like this item`**: the PDF is for another paper, or the item's
  metadata is wrong. Look before overriding with `--no-title-check`.
- **`import outcome is uncertain`** (the batch stops): Zotero didn't confirm an
  import. Run `zb get --key K --children`; if no new PDF is there, rerun with
  `--retry-uncertain`. The fetched PDF is kept, so it isn't downloaded again.

Check open tabs (`ztab --tabs <URL prefix>`) before calling a paper unavailable.
`ztab --key K --tab-prefix <prefix> --attach` saves a PDF that is already open in a
tab; duplicates of one URL are fine.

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
   `ztab --key K --download-match <PII> --attach` (a download from the last two hours).

Other in-page sources: on SSRN, `fetch('/sol3/Delivery.cfm?abstractid=<ID>')`
in a `papers.ssrn.com` tab; it needs Automatic downloads too. On IMF, use the
page's "Download PDF" link, fetched in the page. Any PDF already on disk:
`ztab --key K --file PATH --attach`.

## Notes

- If Claude Code's permission check blocks a bulk download, stop and tell the
  user. Do not split the batch to get around it.
- The tool's tabs are in the `zotero-pdf` tab group. It reads only its own tabs,
  and Chrome's download records for the links it opened; never cookies.
