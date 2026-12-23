"""Fetch papers' PDFs in the user's Chrome (through WashU's proxy) and attach them in Zotero.

Order of work for each item: read it from Zotero; skip it if it already has a PDF (or an
earlier import of it is unconfirmed); open the publisher's PDF endpoint or the DOI's page
in a background tab, following the page's own PDF link; check that the PDF belongs to the
item; attach it, recording the import before sending it so a lost answer can't cause a
duplicate. Fetching runs in up to `parallel` tabs, one per publisher; Zotero writes run
one at a time in the main thread.
"""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from .chrome_tabs import BrowseError, ChromeTab
from .downloads import ChromeDownloads
from .identity import check as identity_check
from .model import (LoginRequired, PDFError, SignOnStalled, StopBatch, UncertainImport, Verification, checked_url,
                    normalize_doi)
from .proxy import (PROXY_LOGIN, is_handoff_url, is_login_url, is_proxied, is_proxy_page, proxify, unproxify,
                    via_proxy)
from .publishers import SCRIPT_RESISTANT, candidates, group, resolve
from .state import pdf_digest

CACHE = Path.home() / ".cache" / "zotero-codex-bridge"
# Bot checks. Never answered: the tab is left open for the user.
VERIFICATION = re.compile(r"verify (?:that )?you are (?:a )?human|are you a robot|captcha|security verification"
                          r"|unusual traffic|checking your browser|just a moment\.\.\.", re.I)
EMPTY = {"about:blank", "chrome://newtab/", ""}
SIGN_ON_GRACE = 6    # seconds: a remembered session passes the sign-in pages by itself in less
SIGN_ON_LIMIT = 20   # seconds a sign-on page that asks the user for nothing gets to move on


def bare(url):
    return url.split("?")[0].split("#")[0]


def nofragment(url):
    return url.split("#")[0]


def shown(url):
    """A URL for output: without the proxy or query strings."""
    return bare(unproxify(url))


def where_shown(url):
    """shown(url), saying when the page came through the proxy (so with WashU's access)."""
    if not url:
        return "nothing"
    return shown(url) + (" (through the WashU proxy)" if is_proxied(url) or is_login_url(url) else "")


def asks_user(page):
    """Whether a sign-on page has something for a person to do. The proxy's own pages forward by
    themselves (with a "click here" button in case they don't), so there only a text field counts."""
    return bool(page.get("field") if is_proxy_page(page["url"]) else page.get("control"))


class Bridge:
    """The Zotero bridge, in process."""
    def __init__(self):
        from zotero_bridge import IMPORT_TIMEOUT, BridgeError, call
        self._call, self._error, self.import_timeout = call, BridgeError, IMPORT_TIMEOUT

    def call(self, action, data, **kwargs):
        try:
            return self._call(action, data, **kwargs)
        except self._error as error:
            raise PDFError(str(error)) from error

    def get(self, ref):
        return self.call("item.get", {"item": ref, "children": True})

    def attach(self, ref, path):
        result = self.call("item.attach", {"item": ref, "attachments": [
            {"path": str(path), "contentType": "application/pdf"}]}, timeout=self.import_timeout)
        attachments = (result or {}).get("attachments") or []
        if not attachments or not attachments[-1].get("key"):
            raise PDFError("Zotero did not return the new attachment's key")
        return attachments[-1]["key"]


def pdf_children(item):
    return [c for c in item.get("children", []) if not c.get("deleted")
            and c.get("itemType") == "attachment" and c.get("contentType") == "application/pdf"]


@dataclass
class Job:
    key: str
    library_id: int | None = None
    item: dict = field(default_factory=dict)
    urls: list = field(default_factory=list)
    path: Path | None = None   # a PDF fetched earlier and not yet attached
    explicit: bool = False     # urls came from --open: don't second-guess them with the item's DOI

    @property
    def ref(self):
        return {"key": self.key, **({"libraryID": self.library_id} if self.library_id is not None else {})}

    @property
    def name(self):
        return f"{self.library_id or 'user'}-{self.key}"

    @property
    def doi(self):
        """The item's DOI, unless --open overrides it (the DOI may be the thing that is wrong)."""
        if self.explicit:
            return ""
        try:
            return normalize_doi(self.item.get("DOI") or "")
        except PDFError:
            return ""

    @property
    def group(self):
        return group(self.doi, self.urls[0] if self.urls else "")


@dataclass
class Options:
    attach: bool = False
    add: bool = False
    retry_uncertain: bool = False
    proxy: bool = True
    parallel: int = 3
    timeout: float = 30
    login_timeout: float = 300
    wait_login: bool = True
    keep_open: bool = False
    title_check: bool = True
    out: Path | None = None
    max_bytes: int = 100 * 1024 * 1024


def notify(text):
    print(text, file=sys.stderr, flush=True)
    subprocess.run(["osascript", "-e", f'display notification "{text}" with title "Zotero PDF" sound name "Glass"'],
                   capture_output=True, timeout=10)


class Fetcher:
    """Gets one paper's PDF in its own background tab. Shared by the worker threads."""
    def __init__(self, options, downloads=None, notify=notify):
        self.options, self.downloads, self.notify = options, downloads, notify
        self.login_lock = threading.Lock()
        self.signed_in = 0.0        # when a sign-in last finished
        self.login_failed = None    # set when the user's sign-in timed out: other tabs stop too
        self.signing_in = threading.Event()   # no new paper starts while the user signs in
        self.claim_lock = threading.Lock()
        self.claimed = set()        # Chrome download ids already taken by a tab

    def fetch(self, job, workdir):
        """(path, url the PDF came from)."""
        tab = ChromeTab.open()
        keep = self.options.keep_open
        try:
            seen, paywall, where, refused = set(), [], None, None   # pages opened for this paper
            missed = []   # links that turned into downloads never found in Chrome's record
            for url in job.urls:
                if url.startswith("https://doi.org/") and job.doi and not job.explicit:
                    url = resolve(job.doi) or url
                try:
                    path, where = self._follow(tab, job, via_proxy(url) if self.options.proxy else url,
                                               workdir, seen, paywall, missed)
                except (BrowseError, SignOnStalled) as error:   # e.g. Chrome refused the navigation: try the next URL
                    refused = error
                    continue
                if path:
                    return path, where
            if paywall:
                raise PDFError(f"no access: {shown(paywall[-1])} offers to sell the article "
                               "(WashU lacks it there; try JSTOR)")
            if missed:
                raise PDFError(f"{shown(missed[-1])} started a Chrome download that never appeared in Chrome's "
                               "download record; it may be in ~/Downloads (`--download-match "
                               f"{job.doi or 'TEXT'}`), else rerun. Not evidence of missing access")
            if refused and (not where or isinstance(refused, SignOnStalled)):
                raise refused
            raise PDFError(f"not a PDF; ended on {where_shown(where)}, a page with no PDF this tool could get "
                           "(no subscription, or a PDF link it does not know): look at the page before "
                           "concluding, then try JSTOR")
        except StopBatch:
            keep = True
            raise
        finally:
            if not keep:
                try:
                    tab.close()
                except PDFError:
                    pass

    def _follow(self, tab, job, start, workdir, seen, paywall, missed):
        """Open start and, depth first, up to two levels of the page's own PDF links."""
        todo, opened, where = [(start, 2)], 0, start
        while todo and opened < 5:
            url, hops = todo.pop(0)
            if nofragment(url) in seen:
                continue
            seen.add(nofragment(url))
            opened += 1
            page, stalled = None, False
            while page is None:   # again if another tab's sign-in finished meanwhile, or once if sign-on stalled
                started = time.monotonic()
                baseline = self._baseline()
                result = tab.goto(url, self.options.timeout)
                if result.get("aborted"):
                    path = self._downloaded(url, baseline, job, workdir)
                    if path:
                        return path, url
                    if baseline is not None:
                        missed.append(url)
                elif result.get("challenge"):
                    raise Verification(f"verification page at {shown(result.get('url') or url)}; "
                                       "tab left open: hand it to the user")
                try:
                    page = self._settle(tab, job, started, url)
                except SignOnStalled:
                    if stalled:
                        raise
                    stalled = True
            where = page["url"]
            seen.add(nofragment(where))
            if page.get("ct") == "application/pdf":
                path = tab.save_pdf(workdir / f"{job.key}-tab")
                if path:
                    return path, where
            if page.get("paywall"):
                paywall.append(where)
            if VERIFICATION.search(page.get("title", "") + "\n" + page.get("text", "")):
                raise Verification(f"verification page at {shown(where)}; tab left open: hand it to the user")
            if hops:
                links = [self._routed(link, where) for link in page.get("links", [])]
                todo[0:0] = [(link, hops - 1) for link in links if nofragment(link) not in seen]
        return None, where

    def _routed(self, link, page_url):
        """Keep following links inside the proxy when the page came through it."""
        if is_proxied(page_url) and not is_proxied(link) and not link.startswith(PROXY_LOGIN):
            return proxify(link) or link
        return link

    def _baseline(self):
        try:
            return self.downloads.baseline() if self.downloads else None
        except PDFError:
            return None

    def _downloaded(self, url, baseline, job, workdir):
        """The PDF Chrome downloaded for exactly this URL, moved out of ~/Downloads once checked."""
        if baseline is None:
            return None
        original = nofragment(unproxify(url))
        needles = list(dict.fromkeys([nofragment(url), original, proxify(original) or original]))
        found = self.downloads.wait(needles, baseline, self.options.timeout,
                                    claim=self._claim)
        if not found:
            return None
        target = workdir / f"{job.key}-download.pdf"
        shutil.copyfile(found, target)
        try:
            pdf_digest(target, self.options.max_bytes)
        except PDFError:
            target.unlink(missing_ok=True)
            return None
        found.unlink(missing_ok=True)   # this run made the download, and a checked copy exists
        return target

    def _claim(self, identity):
        """Each Chrome download goes to one tab only."""
        with self.claim_lock:
            if identity in self.claimed:
                return False
            self.claimed.add(identity)
            return True

    def _probe(self, tab, job, wait=None):
        """Read the page once it has loaded (retries while it is between documents)."""
        deadline = time.monotonic() + (wait or self.options.timeout)
        while True:
            try:
                page = tab.probe(job.doi)   # empty with --open: links aren't filtered by DOI
                if page.get("ready") == "complete" or page.get("ct") == "application/pdf":
                    return page
            except BrowseError:
                page = None
            if time.monotonic() > deadline:
                if page:
                    return page
                raise PDFError("the page did not finish loading")
            time.sleep(0.3)

    def _settle(self, tab, job, started, url):
        """The loaded page, after any sign-in. None: open the URL again (another tab's
        sign-in finished after this navigation started)."""
        page = self._probe(tab, job)
        if page.get("ct") == "application/pdf" or not is_login_url(page["url"]):
            return page
        if self._needs_user(tab, job, url):
            if self._sign_in(tab, started):
                return None
            if self._needs_user(tab, job, url):
                raise SignOnStalled(f"WashU sign-on came back to {shown(tab.url())} after a sign-in (tried twice)")
        return self._probe(tab, job)

    def _needs_user(self, tab, job, url):
        """Let single sign-on pass by itself. False: it reached the publisher. True: a page is
        waiting for the user. SignOnStalled: it stopped where nobody has anything to do."""
        start, page, blank = time.monotonic(), None, 0
        while True:
            time.sleep(1)
            try:
                now = tab.probe(job.doi)
            except BrowseError:
                now = None   # between pages
            if now and now["url"] not in EMPTY:
                page = now
                if page.get("ct") == "application/pdf" or not is_login_url(page["url"]):
                    return False
                # An empty document has nothing that could move it on: don't wait for it.
                blank = blank + 1 if (page.get("blank") and page.get("ready") == "complete"
                                      and is_proxy_page(page["url"])) else 0
                if blank == 2:
                    raise SignOnStalled(
                        f"the WashU proxy sent an empty page for {urlsplit(unproxify(url)).hostname} (tried twice), "
                        "as it does for sites it does not cover; no sign-in is needed. Try JSTOR, or --direct if "
                        "the article is open access")
                if time.monotonic() - start >= SIGN_ON_GRACE and asks_user(page):
                    return True
            if time.monotonic() - start >= SIGN_ON_LIMIT:
                where = f"{shown(page['url'])} ({page.get('title') or 'no title'})" if page else "an unreadable page"
                raise SignOnStalled(f"WashU sign-on stopped at {where}, which asks for nothing (tried twice); "
                                    "rerun this paper later")

    def _signed_in(self, tab, seconds):
        """Whether the user finished signing in: the tab left the sign-in pages, or reached the
        proxy's hand-off page (which may lead nowhere, but not for lack of a sign-in)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(1)
            current = tab.url()
            if current and current not in EMPTY and (not is_login_url(current) or is_handoff_url(current)):
                return True
        return False

    def _sign_in(self, tab, started):
        """Wait for the user to sign in. True: someone signed in since `started`; navigate again."""
        if not self.options.wait_login:
            raise LoginRequired("WashU sign-in page; tab left open: ask the user to sign in, then rerun")
        with self.login_lock:   # one sign-in at a time; it covers every tab
            if self.login_failed:
                raise LoginRequired(self.login_failed)
            if self.signed_in > started:
                return True
            self.signing_in.set()
            try:
                self.notify(f"WashU sign-in needed in Chrome; waiting up to {self.options.login_timeout:g} s")
                try:
                    tab.foreground()
                except PDFError:
                    pass
                if not self._signed_in(tab, self.options.login_timeout):
                    self.login_failed = (f"WashU sign-in not finished in {self.options.login_timeout:g} s; "
                                         "tab left open: ask the user to sign in, then rerun")
                    raise LoginRequired(self.login_failed)
                self.signed_in = time.monotonic()
            finally:
                self.signing_in.clear()
        return False


class NotRun(PDFError):
    """The batch stopped before this paper was started."""


def fetch_all(jobs, fetcher, workdir, parallel, halt=lambda: None):
    """Yield (job, path, url, error) as fetches finish: up to `parallel` tabs, one per
    publisher. After a StopBatch (sign-in, verification) or once halt() returns a reason,
    no new paper starts; those not started come back with a NotRun error."""
    pending, busy, running, stopped = list(jobs), set(), {}, None
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        while pending or running:
            stopped = stopped or halt()
            signing_in = getattr(fetcher, "signing_in", None)
            while not stopped and len(running) < max(1, parallel) and not (signing_in and signing_in.is_set()):
                job = next((j for j in pending if j.group not in busy), None)
                if not job:
                    break
                pending.remove(job)
                busy.add(job.group)
                running[pool.submit(fetcher.fetch, job, workdir)] = job
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                job = running.pop(future)
                busy.discard(job.group)
                try:
                    path, url = future.result()
                    yield job, path, url, None
                except Exception as error:   # reported per paper
                    if isinstance(error, StopBatch):
                        stopped = str(error)
                    yield job, None, None, error
    for job in pending:
        yield job, None, None, NotRun(f"stopped ({stopped})")


class Saver:
    def __init__(self, bridge, log, options):
        self.bridge, self.log, self.options = bridge, log, options

    def prepare(self, key, library_id=None, url=None, fetch=True):
        """A Job, or a finished result (skipped, or an earlier import confirmed). With fetch,
        the job has the URLs to open, and a PDF fetched by an earlier run if one is waiting."""
        job = Job(key, library_id, explicit=bool(url))
        job.item = self.bridge.get(job.ref)
        if (job.item.get("deleted") or job.item.get("parentItem")
                or job.item.get("itemType") in {None, "attachment", "note", "annotation"}):
            raise PDFError("not a regular item in the library (or in the Trash)")
        earlier = self.log.get(job.name)
        if earlier:
            attached = self.reconcile(job, earlier, retry=self.options.retry_uncertain)
            if attached:
                return {"key": key, "status": "ok", "attachment": attached, "note": "earlier import confirmed"}
        pdfs = pdf_children(job.item)
        if pdfs and not self.options.add:
            return {"key": key, "status": "skipped", "note": "already has a PDF (" + pdfs[0]["key"] + ")"}
        if not fetch:
            return job
        if url:
            job.urls = [checked_url(url)]
            return job   # a PDF kept from an earlier run may be the wrong one: fetch this URL
        if job.doi.lower().startswith(SCRIPT_RESISTANT):
            raise PDFError(f"ScienceDirect blocks script-driven tabs; use the click flow "
                           f"(references/pdf-downloads.md). DOI {job.doi}")
        job.urls = candidates(job.doi, job.item.get("url", ""))
        if not job.urls:
            raise PDFError("the item has no DOI or URL; pass --open URL")
        cached = self.pending_path(job)
        if cached.exists():
            try:
                pdf_digest(cached, self.options.max_bytes)
                job.path = cached
            except PDFError:
                cached.unlink(missing_ok=True)
        return job

    def pending_path(self, job):
        return CACHE / "pending" / f"{job.name}.pdf"

    def keep(self, job, path):
        """Keep a fetched PDF for the next run (the batch stopped before attaching it)."""
        kept = self.pending_path(job)
        if Path(path) != kept:
            kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(path, kept)
        return kept

    def finish(self, job, path, via=None, *, source=None, delete_source=False):
        """Check the PDF and attach it (or keep it, without --attach). Returns a result.

        source: the user's own file the PDF was copied from (--file, --from-downloads); it is
        deleted with delete_source, and only if unchanged since it was copied."""
        result = {"key": job.key, "status": "ok", "bytes": path.stat().st_size}
        if via and shown(via) not in {shown(u) for u in job.urls}:
            result["via"] = urlsplit(shown(via)).hostname   # the PDF came from a link on this site
        digest = pdf_digest(path, self.options.max_bytes)
        if self.options.title_check:
            ok, note = identity_check(job.item, path)
            result["check"] = note
            if not ok:
                raise PDFError(f"PDF does not look like this item ({note}); not attached")
        if self.options.out:
            self.options.out.mkdir(parents=True, exist_ok=True)
            target = self.options.out / f"{job.key}.pdf"
            if not (target.exists() and target.samefile(path)):
                shutil.copyfile(path, target)
            result["path"] = str(target)
        if not self.options.attach:
            if not self.options.out:
                result["path"] = str(self.keep(job, path))
            return result
        if source is None:
            path = self.keep(job, path)   # until Zotero confirms it: a failed attach needs no new download
        result["attachment"], note = self.attach(job, path, digest)
        if note:
            result["note"] = note
        if source is None:
            path.unlink(missing_ok=True)
        elif delete_source:
            source, stamp = source
            try:
                if (source.stat().st_size, source.stat().st_mtime_ns) == stamp:
                    source.unlink()
                    result["note"] = "source deleted"
                else:
                    result["note"] = "source changed meanwhile; not deleted"
            except OSError as error:
                result["note"] = f"source not deleted ({error.strerror or error})"
        return result

    def attach(self, job, path, digest):
        """Attach under a name unique to these bytes, so a later run can tell this import
        from any other PDF; then rename it as Zotero names files. (key, note)."""
        item = self.bridge.get(job.ref)   # fresh: the user may have added a PDF meanwhile
        if pdf_children(item) and not self.options.add:
            raise PDFError("a PDF was attached meanwhile; not adding another (use --add)")
        name = f"{job.key}-{digest[:12]}.pdf"
        upload = CACHE / "outbox" / name
        upload.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(path, upload)
        entry = {"ref": job.ref, "before": [c["key"] for c in item.get("children", [])], "filename": name,
                 "sent": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        self.log.set(job.name, entry)
        try:
            try:
                key = self.bridge.attach(job.ref, upload)
            except PDFError as error:
                message = str(error).lower()
                timed_out = any(t in message for t in ("timed out", "unavailable", "unknown"))
                try:
                    found = self._ours(job, entry)
                except PDFError as lookup:
                    raise UncertainImport("Zotero stopped answering during the import; do not retry until "
                                          f"`zb get --key {job.key} --children` shows whether it arrived") from lookup
                if found:
                    key = found
                elif not timed_out:
                    self.log.clear(job.name)   # Zotero refused the file: nothing was imported
                    raise
                else:
                    raise UncertainImport(f"import outcome is uncertain ({error}); check `zb get --key {job.key} "
                                          "--children`, then rerun with --retry-uncertain if no PDF arrived") from error
            self.log.set(job.name, {**entry, "key": key})
            try:
                confirmed = key in {c["key"] for c in pdf_children(self.bridge.get(job.ref))}
            except PDFError as error:
                raise UncertainImport(f"Zotero answered {key} but could not confirm it; rerun once Zotero "
                                      "answers") from error
            if not confirmed:
                raise UncertainImport(f"Zotero answered {key} but it is not under the item; inspect it before rerunning")
            self.log.clear(job.name)
        finally:
            upload.unlink(missing_ok=True)
        return key, self._rename(job, key)

    def _rename(self, job, key):
        """Name the file from the item's metadata, as Zotero does. A note if that failed."""
        ref = {**job.ref, "key": key}
        try:
            entries = self.bridge.call("attachments.rename", {"items": [ref]}) or []
        except PDFError as error:
            return f"file not renamed ({str(error)[:80]})"
        failed = [e for e in (entries if isinstance(entries, list) else entries.get("results", []))
                  if e.get("status") == "failed"]
        return f"file not renamed ({failed[0].get('reason', 'failed')})" if failed else None

    def _ours(self, job, entry):
        """The attachment this import created, if it is under the item: the key Zotero
        answered, else the one new PDF with the import's unique file name."""
        children = pdf_children(self.bridge.get(job.ref))
        if entry.get("key") in {c["key"] for c in children}:
            return entry["key"]
        new = [c["key"] for c in children if c["key"] not in entry.get("before", [])
               and c.get("filename") == entry.get("filename")]
        return new[0] if len(new) == 1 else None

    def reconcile(self, job, earlier, retry=False):
        """An import sent by an earlier run was never confirmed. If it arrived, it is
        confirmed now. If not, only --retry-uncertain sends it again (the entry stays
        until the new import replaces it)."""
        found = self._ours(job, earlier)
        if found:
            self.log.clear(job.name)
            self.pending_path(job).unlink(missing_ok=True)
            return found
        if retry:
            return None
        raise UncertainImport(f"an import sent at {earlier.get('sent', '?')} was never confirmed; check "
                              f"`zb get --key {job.key} --children`, then rerun with --retry-uncertain "
                              "if no PDF arrived")
