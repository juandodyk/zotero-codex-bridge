#!/usr/bin/env python3
"""Attach a PDF that is already open in a Chrome tab to a Zotero item.

For publishers that refuse script-driven tabs (ScienceDirect): the agent opens
the article page with the Claude in Chrome extension and clicks its own
"View PDF" button. If the PDF loads, this script saves that tab's document via
Chrome's AppleScript `save`, checks that the bytes are a PDF, and attaches it.
It never navigates, reads cookies, or touches tabs other than the match.

It can also attach a PDF already on disk: the newest Chrome download whose URL
contains a given text (--download-match), a file named <KEY>.pdf in ~/Downloads
(--from-downloads; this is how in-page "blob" downloads are found, since their
URL carries no PII or DOI), or any path (--file). Before attaching, the PDF's
first pages are checked against the item's title (word overlap >= 0.5), or else
against all author names plus the year or first page (for garbled scans); scans
without a text layer pass with a note. --no-title-check skips this.

Usage:
  zotero_tab_pdf.py --key K --open URL [--proxy] --attach     # own background tab; closed afterwards
  zotero_tab_pdf.py --key K --tab-prefix https://pdf.sciencedirectassets.com/ --attach [--close]
  zotero_tab_pdf.py --key K1 K2 ... --from-downloads --attach --delete-source
  zotero_tab_pdf.py --key K --file /abs/paper.pdf --attach
  zotero_tab_pdf.py --tabs https://onlinelibrary-wiley-com.libproxy.washu.edu/   # list matching tab URLs
Prints one line per key ("KEY ok ..." or "KEY FAILED: ..."); --json for JSON.
"""
import re
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parent))
from zotero_pdf.chrome_tabs import ChromeTab  # noqa: E402
from zotero_pdf.model import PDFError, checked_key  # noqa: E402

BRIDGE = Path(__file__).resolve().parent / "zotero_bridge.py"


def save_tab(tab, directory):
    stem = Path(directory) / "tab"
    tab.save(str(stem))
    for _ in range(60):
        files = [p for p in Path(directory).glob("tab*") if p.is_file()]
        if files and not any(p.name.endswith(".crdownload") for p in files):
            break
        time.sleep(0.25)
    for path in sorted(Path(directory).glob("tab*")):
        if path.is_file():
            with open(path, "rb") as handle:
                if handle.read(5) == b"%PDF-":
                    return path
    return None


def pdf_links(directory):
    """The publisher's own PDF links in an HTML page that save_tab wrote, best first; may be relative.

    1. The citation_pdf_url meta tag.
    2. Ingenta (Annual Reviews and others): no meta tag; the PDF sits behind a download
       form whose action is the PDF's address, and a plain GET returns it for subscribers.
    3. Wiley: citation_pdf_url leads to an HTML viewer page that wraps /doi/pdfdirect/<doi>.
    4. Atypon without a meta tag (University of Chicago Press): the page's /doi/pdf/<doi>
       link. Its ?download=true variant makes Chrome download the file instead of showing
       it in the tab, so the query is dropped."""
    import html
    found = []
    for path in Path(directory).glob("tab*"):
        if path.is_file():
            text = path.read_text(errors="ignore")[:1000000]
            for pattern, flags in (
                    (r'<meta[^>]+name="citation_pdf_url"[^>]+content="([^"]+)"', 0),
                    (r'<meta[^>]+content="([^"]+)"[^>]+name="citation_pdf_url"', 0),
                    (r'<form[^>]+action="([^"]+\.pdf\?[^"]*mimeType=pdf[^"]*)"', re.I),
                    (r'"(/doi/pdfdirect/10\.[^"?#]+)', 0),
                    (r'href="(/doi/pdf/10\.[^"?#]+)', 0)):
                m = re.search(pattern, text, flags)
                if m and html.unescape(m.group(1)) not in found:
                    found.append(html.unescape(m.group(1)))
    return found


def from_download(pii_or_text):
    """Newest completed Chrome download whose URL chain contains the given text.

    Reads only Chrome's download table rows that match; nothing else in history.
    """
    import shutil
    import sqlite3
    from zotero_pdf.browser import chrome_history
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / "History"
        shutil.copyfile(chrome_history(), copy)
        with sqlite3.connect(copy) as db:
            rows = db.execute(
                """SELECT DISTINCT d.id, d.target_path FROM downloads d
                   JOIN downloads_url_chains u ON u.id = d.id
                   WHERE d.state = 1 AND u.url LIKE ? ORDER BY d.id DESC LIMIT 1""",
                (f"%{pii_or_text}%",)).fetchall()
    if not rows:
        raise PDFError("No completed Chrome download matches; ask the user to press download in the PDF tab")
    path = Path(rows[0][1])
    with open(path, "rb") as handle:
        if handle.read(5) != b"%PDF-":
            raise PDFError(f"{path.name} is not a PDF")
    return path


def title_check(key, path):
    """Does the PDF look like this item? Returns (ok, note).

    Passes when at least half of the title's words (5+ letters) appear in the first
    three pages. Old scans often have a garbled text layer, so it also passes when every
    author's last name appears together with the year or the first page number. A PDF
    without any text layer cannot be checked and passes with a note, so the caller
    should mention it to the user."""
    out = subprocess.run([sys.executable, str(BRIDGE), "get", "--key", key, "--raw"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise PDFError("Could not read the Zotero item: " + (out.stderr or out.stdout).strip()[:200])
    item = json.loads(out.stdout)
    title = item.get("title", "")
    text = subprocess.run(["pdftotext", "-l", "3", str(path), "-"], capture_output=True, text=True).stdout
    if len(text.strip()) < 200:
        return True, "no text layer (scan); title not checked"
    words = lambda s: set(re.findall(r"[a-z]{5,}", s.lower()))
    want = words(title)
    share = len(want & words(text)) / max(1, len(want))
    if share >= 0.5:
        return True, f"title words found: {share:.2f}"
    low = text.lower()
    names = [c.get("lastName", "") for c in item.get("creators", [])
             if c.get("creatorType", "author") == "author" and c.get("lastName")]
    year = (re.search(r"\d{4}", item.get("date", "")) or [None])[0]
    first_page = (item.get("pages") or "").split("-")[0].strip()
    if names and all(n.lower() in low for n in names) and (
            (year and year in text) or (first_page and re.search(rf"\b{re.escape(first_page)}\b", text))):
        return True, f"title words found: {share:.2f}; matched on authors and year/page (garbled text layer?)"
    return False, f"title words found: {share:.2f}; authors with year or page not found either"


def from_file(path):
    path = Path(path).expanduser()
    if not path.is_file():
        raise PDFError(f"{path} not found; was the download saved under that name?")
    with open(path, "rb") as handle:
        if handle.read(5) != b"%PDF-":
            raise PDFError(f"{path.name} is not a PDF (an HTML or security-check page?)")
    return path


PROXY = "https://libproxy.washu.edu/login?url="
LOGIN_HINTS = ("login", "idp", "shibboleth", "duosecurity", "sso", "cas/")


def attach(key, path):
    out = subprocess.run([sys.executable, str(BRIDGE), "attach", "--key", key,
                          "--attachments", json.dumps([{"path": str(path), "contentType": "application/pdf"}])],
                         capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise PDFError("Zotero attach failed: " + (out.stderr or out.stdout).strip()[:300])
    atts = (json.loads(out.stdout or "null") or {}).get("attachments") or []
    return atts[-1].get("key", "?") if atts else "?"


def check_and_attach(key, path, args, result):
    if not args.no_title_check:
        ok, note = title_check(key, path)
        result["title_check"] = note
        if not ok:
            raise PDFError(f"PDF does not look like this item ({note}); not attached")
    if args.out:
        Path(args.out).write_bytes(Path(path).read_bytes())
    if args.attach:
        result["attachment"] = attach(key, path)


def bare(url):
    return url.split("?")[0].split("#")[0]


def open_tab(url, timeout):
    """Open url in a new background tab and wait until it stops loading and redirecting."""
    tab = ChromeTab().create()
    tab.navigate(url)
    return tab, wait_stable(tab, timeout) or url


def wait_stable(tab, timeout):
    deadline, last, stable = time.time() + timeout, None, 0
    while time.time() < deadline:
        time.sleep(1)
        current, loading = tab.status()
        stable = stable + 1 if (not loading and current == last) else 0
        last = current
        if stable >= 2:
            break
    return last


def from_tab(key, tab, args, result, follow=False, hops=2, seen=None):
    """Save the tab's PDF; with follow, go through up to `hops` of the page's own PDF links first."""
    seen = set() if seen is None else seen
    with tempfile.TemporaryDirectory() as directory:
        pdf = save_tab(tab, directory)
        if not pdf and follow and hops > 0:
            here = tab.status()[0] or ""
            seen.add(bare(here))
            for link in pdf_links(directory):
                link = urljoin(here, link)   # form actions and Atypon links are relative to the page
                if link.startswith("https://") and bare(link) not in seen:
                    seen.add(bare(link))
                    result["followed"] = bare(link)
                    tab.navigate(link)
                    wait_stable(tab, args.timeout)
                    return from_tab(key, tab, args, result, follow=True, hops=hops - 1, seen=seen)
        if not pdf:
            return False
        final = Path(directory) / f"{key}.pdf"
        pdf.rename(final)
        result["bytes"] = final.stat().st_size
        check_and_attach(key, final, args, result)
    return True


def one(key, args):
    result = {"key": key}
    if args.download_match or args.from_downloads or args.file:
        path = (from_download(args.download_match) if args.download_match
                else from_file(args.file or Path.home() / "Downloads" / f"{key}.pdf"))
        result["bytes"] = path.stat().st_size
        check_and_attach(key, path, args, result)
        if args.attach and args.delete_source and not args.download_match:
            path.unlink()
            result["deleted_source"] = True
        return result
    if args.open:
        tab, final = open_tab((PROXY + args.open) if args.proxy else args.open, args.timeout)
        try:
            if not from_tab(key, tab, args, result, follow=True):
                where = bare(tab.status()[0] or final)
                if any(h in where.lower() for h in LOGIN_HINTS):
                    args.close = False
                    raise PDFError(f"sign-in page ({where}); tab left open: ask the user to sign in, then rerun")
                raise PDFError(f"not a PDF; landed on {where}" + (f" after following {result['followed']}" if result.get("followed") else "")
                              + " (/abs/ or article page: no subscription, or a PDF link this script does not "
                              "know: check the page before concluding, then try JSTOR; "
                              "a verification page: stop and hand it to the user)")
        finally:
            if args.close:
                tab.close()
        return result
    tabs = ChromeTab.find(args.tab_prefix)
    if len(tabs) > 1 and len({t.status()[0] for t in tabs}) == 1:
        tabs = tabs[:1]   # duplicates of the same URL (e.g. a rerun reopened it): use the first
    if len(tabs) != 1:
        raise PDFError(f"{len(tabs)} tabs match the prefix; exactly one must (see --tabs)")
    tab = tabs[0]
    if tab.status()[1]:
        raise PDFError("The tab is still loading; retry when the PDF is shown")
    if not from_tab(key, tab, args, result):
        raise PDFError("The tab is not showing a PDF (security check or HTML page?); hand it to the user")
    if args.close:
        tab.close()
    return result


def line(r):
    if not r.get("ok"):
        return f"{r['key']} FAILED: {r['error']}"
    parts = [r["key"], "ok", f"{r.get('bytes', 0) / 1e6:.1f}MB"]
    if r.get("followed"):
        parts.append(f"via {r['followed']}")
    if r.get("attachment"):
        parts.append(f"attached {r['attachment']}")
    if r.get("title_check"):
        parts.append(f"({r['title_check']})")
    if r.get("deleted_source"):
        parts.append("source deleted")
    return " ".join(parts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--key", nargs="+", help="Parent Zotero item key(s); several only with --from-downloads")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--open", help="Open this URL (PDF link, DOI or article page) in an own background tab, "
                        "follow the page's citation_pdf_url or PDF download form if needed, save the PDF, close the tab")
    source.add_argument("--tab-prefix", help="URL prefix of an open PDF tab (one tab, or duplicates of one URL)")
    source.add_argument("--download-match",
                        help="Text in the download URL (e.g. the PII) of a PDF the user downloaded in Chrome")
    source.add_argument("--from-downloads", action="store_true",
                        help="Use ~/Downloads/<KEY>.pdf (in-page blob downloads named after the item key)")
    source.add_argument("--file", help="Use this PDF file")
    source.add_argument("--tabs", metavar="PREFIX", help="Only list the URLs of tabs starting with PREFIX")
    parser.add_argument("--proxy", action="store_true", help="With --open: go through the WashU EZproxy")
    parser.add_argument("--timeout", type=float, default=30, help="With --open: seconds to wait (default 30)")
    parser.add_argument("--keep-open", dest="close", action="store_false", default=None,
                        help="With --open: leave the tab open")
    parser.add_argument("--no-title-check", action="store_true", help="Skip the title check")
    parser.add_argument("--delete-source", action="store_true",
                        help="With --from-downloads or --file: delete the file after a successful attach")
    parser.add_argument("--attach", action="store_true", help="Attach to the Zotero item")
    parser.add_argument("--close", action="store_true", help="With --tab-prefix: close the tab after saving")
    parser.add_argument("--out", help="Also keep a copy at this path")
    parser.add_argument("--json", action="store_true", help="JSON output")
    args = parser.parse_args(argv)
    if args.tabs:
        urls = [bare(u) for u in ChromeTab.urls(args.tabs)]
        print(json.dumps(urls) if args.json else ("\n".join(urls) or "(no matching tabs)"))
        return 0
    if not args.key:
        parser.error("--key is required")
    if len(args.key) > 1 and not args.from_downloads:
        parser.error("several keys only with --from-downloads")
    if args.close is None:
        args.close = bool(args.open)
    results = []
    for raw in args.key:
        try:
            results.append({"ok": True, **one(checked_key(raw), args)})
        except PDFError as error:
            results.append({"ok": False, "key": raw, "error": str(error)})
    if args.json:
        print(json.dumps(results[0] if len(results) == 1 else results))
    else:
        print("\n".join(line(r) for r in results))
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
