#!/usr/bin/env python3
"""Get publisher PDFs through WashU library access in the user's Chrome and attach them in Zotero.

  zotero_tab_pdf.py --key K1 K2 ... --attach        # each item's DOI, background tabs, WashU proxy
  zotero_tab_pdf.py --key K --open URL --attach     # one item, from a given page or PDF link
  zotero_tab_pdf.py --key K --tab-prefix https://pdf.sciencedirectassets.com/ --attach [--close]
  zotero_tab_pdf.py --key K1 K2 ... --from-downloads --attach --delete-source   # ~/Downloads/<KEY>.pdf
  zotero_tab_pdf.py --key K --file /abs/paper.pdf --attach
  zotero_tab_pdf.py --key K --download-match <PII> --attach   # a PDF the user downloaded in Chrome
  zotero_tab_pdf.py --tabs https://onlinelibrary-wiley-com.libproxy.washu.edu/   # list matching tab URLs

Items that already have a PDF are skipped (--add to add another). Each PDF is checked
against its item (DOI, title words, or authors with year or page) before it is attached.
Prints one line per key: "KEY ok ...", "KEY skipped: ...", "KEY FAILED: ..." or
"KEY not run: ..."; --json for JSON. Exit 0 when every key is ok or skipped, 3 when a
sign-in is pending, else 1.
"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from zotero_pdf.chrome_tabs import ChromeTab  # noqa: E402
from zotero_pdf.downloads import ChromeDownloads  # noqa: E402
from zotero_pdf.model import LoginRequired, PDFError, UncertainImport, checked_key  # noqa: E402
from zotero_pdf.saver import CACHE, Bridge, Fetcher, NotRun, Options, Saver, bare, fetch_all  # noqa: E402
from zotero_pdf.state import ImportLog, process_lock  # noqa: E402


def line(r):
    if r["status"] == "failed":
        return f"{r['key']} FAILED: {r['error']}"
    if r["status"] in ("skipped", "not run"):
        return f"{r['key']} {r['status']}: {r.get('note') or r.get('error', '')}"
    parts = [r["key"], "ok"]
    if r.get("bytes"):
        parts.append(f"{r['bytes'] / 1e6:.1f}MB")
    if r.get("via"):
        parts.append(f"via {r['via']}")
    if r.get("attachment"):
        parts.append(f"attached {r['attachment']}")
    elif r.get("path"):
        parts.append(f"saved {r['path']}")
    if r.get("check"):
        parts.append(f"({r['check']})")
    if r.get("note"):
        parts.append(f"[{r['note']}]")
    return " ".join(parts)


def failed(key, error):
    return {"key": key, "status": "failed", "error": str(error)}


def from_disk(job, args):
    """A PDF already open in a tab or on disk, copied into the work folder:
    (copy, (original, its size and mtime) or None, the user's tab to close or None)."""
    workdir = Path(args.workdir)
    if args.tab_prefix:
        tabs = ChromeTab.find(args.tab_prefix)
        if len(tabs) > 1 and len({t.status()[0] for t in tabs}) == 1:
            tabs = tabs[:1]   # duplicates of one URL (a rerun reopened it): use the first
        if len(tabs) != 1:
            raise PDFError(f"{len(tabs)} tabs match the prefix; exactly one must (see --tabs)")
        tab = tabs[0]
        if tab.status()[1]:
            raise PDFError("the tab is still loading; retry when the PDF is shown")
        path = tab.save_pdf(workdir / f"{job.key}-tab")
        if not path:
            raise PDFError("the tab is not showing a PDF (security check or HTML page?); hand it to the user")
        return path, None, tab if args.close else None
    if args.download_match:
        original = ChromeDownloads().recent(args.download_match)   # Chrome's file stays put
        copy = workdir / f"{job.key}-download.pdf"
        shutil.copyfile(original, copy)
        return copy, None, None
    original = Path(args.file or Path.home() / "Downloads" / f"{job.key}.pdf").expanduser().resolve()
    if not original.is_file():
        raise PDFError(f"{original} not found; was the download saved under that name?")
    stamp = (original.stat().st_size, original.stat().st_mtime_ns)
    copy = workdir / f"{job.key}-file.pdf"   # a private snapshot: the import can't see later changes
    shutil.copyfile(original, copy)
    with open(copy, "rb") as handle:
        if handle.read(5) != b"%PDF-":
            raise PDFError(f"{original.name} is not a PDF (an HTML or security-check page?)")
    return copy, (original, stamp), None


def run(args, keys):
    options = Options(attach=args.attach, add=args.add, retry_uncertain=args.retry_uncertain,
                      proxy=not args.direct, parallel=args.parallel, timeout=args.timeout,
                      login_timeout=args.login_timeout, wait_login=not args.no_login_wait,
                      keep_open=args.keep_open, title_check=not args.no_title_check,
                      out=Path(args.out).expanduser() if args.out else None)
    results, jobs = {}, []
    with ExitStack() as stack:
        stack.enter_context(process_lock(CACHE / "ztab.lock"))
        args.workdir = stack.enter_context(tempfile.TemporaryDirectory(prefix="ztab-"))
        saver = Saver(Bridge(), ImportLog(CACHE / "imports.json"), options)
        on_disk = args.tab_prefix or args.download_match or args.from_downloads or args.file
        for key in keys:
            try:
                prepared = saver.prepare(key, args.library_id, args.open, fetch=not on_disk)
            except PDFError as error:
                results[key] = failed(key, error)
                continue
            if isinstance(prepared, dict):
                results[key] = prepared
            else:
                jobs.append(prepared)

        stop = []   # why the batch stopped, once it has

        def not_run(job):
            results[job.key] = {"key": job.key, "status": "not run", "error": f"stopped ({stop[0]})"}

        def finish(job, path, via=None, **kwargs):
            try:
                results[job.key] = saver.finish(job, path, via, **kwargs)
                return True
            except (PDFError, OSError) as error:
                results[job.key] = failed(job.key, error)
                if isinstance(error, UncertainImport):
                    stop.append("an import is uncertain")
                return False

        if on_disk:
            for job in jobs:
                if stop:
                    not_run(job)
                    continue
                try:
                    path, source, tab = from_disk(job, args)
                except (PDFError, OSError) as error:
                    results[job.key] = failed(job.key, error)
                    continue
                if finish(job, path, source=source, delete_source=args.delete_source) and tab:
                    try:
                        tab.close()   # the user's tab, once its PDF is safely stored
                    except PDFError:
                        pass
            return [results[key] for key in keys]
        for job in [j for j in jobs if j.path]:   # fetched by an earlier run, not yet attached
            if stop:
                not_run(job)
            else:
                finish(job, job.path)
        try:
            downloads = ChromeDownloads()
            downloads.baseline()
        except (PDFError, OSError):
            downloads = None   # forced downloads then go unnoticed; PDFs shown in the tab still work
        fetcher = Fetcher(options, downloads)
        todo = [j for j in jobs if not j.path]
        halt = lambda: stop[0] if stop else None
        for job, path, via, error in fetch_all(todo, fetcher, Path(args.workdir), options.parallel, halt):
            if isinstance(error, NotRun):
                results[job.key] = {"key": job.key, "status": "not run", "error": str(error)}
            elif error is not None:
                results[job.key] = failed(job.key, error)
                if isinstance(error, LoginRequired):
                    results[job.key]["login"] = True
            elif stop:
                saver.keep(job, path)
                not_run(job)
                results[job.key]["error"] += "; its PDF is kept for the next run"
            else:
                finish(job, path, via)
    return [results[key] for key in keys]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog="\n".join(__doc__.splitlines()[1:]))
    parser.add_argument("--key", nargs="+", help="Zotero item key(s)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--open", help="One item: open this URL (PDF link, DOI or article page) instead of its DOI")
    source.add_argument("--tab-prefix", help="One item: the PDF open in the tab whose URL starts with this")
    source.add_argument("--download-match",
                        help="One item: the PDF the user downloaded in Chrome in the last 2 h whose URL has this text")
    source.add_argument("--from-downloads", action="store_true", help="Use ~/Downloads/<KEY>.pdf for each key")
    source.add_argument("--file", help="One item: use this PDF file")
    source.add_argument("--tabs", metavar="PREFIX", help="Only list the URLs of tabs starting with PREFIX")
    parser.add_argument("--attach", action="store_true", help="Attach to the Zotero items (else only download)")
    parser.add_argument("--add", action="store_true", help="Attach even if the item already has a PDF")
    parser.add_argument("--retry-uncertain", action="store_true",
                        help="Send again an import an earlier run never confirmed (check Zotero first)")
    parser.add_argument("--library-id", type=int, help="Group library ID (default: My Library)")
    parser.add_argument("--direct", action="store_true", help="Open links directly, not through the WashU proxy")
    parser.add_argument("--proxy", action="store_true", help=argparse.SUPPRESS)   # the default
    parser.add_argument("--parallel", type=int, default=3, help="Tabs at once, one per publisher (default 3)")
    parser.add_argument("--timeout", type=float, default=30, help="Seconds per page load (default 30)")
    parser.add_argument("--login-timeout", type=float, default=300,
                        help="Seconds to wait for the user to finish WashU sign-in (default 300)")
    parser.add_argument("--no-login-wait", action="store_true",
                        help="On a sign-in page, stop at once (tab left open) instead of waiting")
    parser.add_argument("--keep-open", action="store_true", help="Leave the tool's tabs open")
    parser.add_argument("--close", action="store_true", help="With --tab-prefix: close the tab after saving")
    parser.add_argument("--no-title-check", action="store_true", help="Skip the check against the item")
    parser.add_argument("--delete-source", action="store_true",
                        help="With --from-downloads or --file: delete the file once attached")
    parser.add_argument("--out", help="Also save each PDF as DIR/<KEY>.pdf")
    parser.add_argument("--json", action="store_true", help="JSON output")
    args = parser.parse_args(argv)
    if args.tabs:
        urls = [bare(u) for u in ChromeTab.urls(args.tabs)]
        print(json.dumps(urls) if args.json else ("\n".join(urls) or "(no matching tabs)"))
        return 0
    if not args.key:
        parser.error("--key is required")
    if len(args.key) > 1 and (args.open or args.tab_prefix or args.download_match or args.file):
        parser.error("--open, --tab-prefix, --download-match and --file take one key")
    if args.delete_source and not (args.from_downloads or args.file):
        parser.error("--delete-source only with --from-downloads or --file")
    try:
        keys = list(dict.fromkeys(checked_key(k) for k in args.key))
    except PDFError as error:
        parser.error(str(error))
    previous = os.umask(0o077)
    try:
        results = run(args, keys)
    except PDFError as error:   # another run holds the lock, Zotero is down, ...
        results = [failed(k, error) for k in keys]
    finally:
        os.umask(previous)
    if args.json:
        print(json.dumps(results[0] if len(results) == 1 else results))
    else:
        print("\n".join(line(r) for r in results))
    if all(r["status"] in ("ok", "skipped") for r in results):
        return 0
    return 3 if any(r.get("login") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
