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
from .model import (LoginRequired, PDFError, StopBatch, UncertainImport, Verification, checked_url,
                    normalize_doi)
from .proxy import PROXY_LOGIN, is_login_url, is_proxied, proxify, unproxify, via_proxy
from .publishers import SCRIPT_RESISTANT, candidates, group, resolve
from .state import pdf_digest

CACHE = Path.home() / ".cache" / "zotero-codex-bridge"
# Bot checks. Never answered: the tab is left open for the user.
VERIFICATION = re.compile(r"verify (?:that )?you are (?:a )?human|are you a robot|captcha|security verification"
                          r"|unusual traffic|checking your browser|just a moment\.\.\.", re.I)
EMPTY = {"about:blank", "chrome://newtab/", ""}


def bare(url):
    return url.split("?")[0].split("#")[0]


def nofragment(url):
    return url.split("#")[0]


def shown(url):
    """A URL for output: without the proxy or query strings."""
    return bare(unproxify(url))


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

    @property
    def ref(self):
        return {"key": self.key, **({"libraryID": self.library_id} if self.library_id is not None else {})}

    @property
    def name(self):
        return f"{self.library_id or 'user'}-{self.key}"

    @property
    def doi(self):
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
        self.signed_in = 0.0   # when a sign-in last finished

    def fetch(self, job, workdir):
        """(path, url the PDF came from)."""
        tab = ChromeTab.open()
        keep = self.options.keep_open
        try:
            seen, paywall, where = set(), [], None   # pages opened for this paper, by any of its URLs
            for url in job.urls:
                if url.startswith("https://doi.org/") and job.doi:
                    url = resolve(job.doi) or url
                path, where = self._follow(tab, job, via_proxy(url) if self.options.proxy else url,
                                           workdir, seen, paywall)
                if path:
                    return path, where
            if paywall:
                raise PDFError(f"no access: {shown(paywall[-1])} offers to sell the article "
                               "(WashU lacks it there; try JSTOR)")
            raise PDFError(f"not a PDF; landed on {shown(where or 'nothing')} (/abs/ or article page: no "
                           "subscription, or a PDF link this tool does not know: check the page before "
                           "concluding, then try JSTOR)")
        except StopBatch:
            keep = True
            raise
        finally:
            if not keep:
                try:
                    tab.close()
                except PDFError:
                    pass

    def _follow(self, tab, job, start, workdir, seen, paywall):
        """Open start and, depth first, up to two levels of the page's own PDF links."""
        todo, opened, where = [(start, 2)], 0, start
        while todo and opened < 5:
            url, hops = todo.pop(0)
            if nofragment(url) in seen:
                continue
            seen.add(nofragment(url))
            opened += 1
            baseline = self._baseline()
            result = tab.goto(url, self.options.timeout)
            if result.get("aborted"):
                path = self._downloaded(url, baseline, job, workdir)
                if path:
                    return path, url
            elif result.get("challenge"):
                raise Verification(f"verification page at {shown(result.get('url') or url)}; "
                                   "tab left open: hand it to the user")
            page = self._settle(tab, job, url)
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
        """The PDF Chrome downloaded for url, moved out of ~/Downloads."""
        needle = urlsplit(unproxify(url)).path
        if baseline is None or len(needle) < 6:
            return None
        source = self.downloads.wait(needle, baseline, self.options.timeout)
        if not source:
            return None
        target = workdir / f"{job.key}-download.pdf"
        shutil.copyfile(source, target)
        with open(target, "rb") as handle:
            if handle.read(5) != b"%PDF-":
                target.unlink()
                return None
        source.unlink(missing_ok=True)   # this run made the download
        return target

    def _probe(self, tab, job, wait=None):
        """Read the page once it has loaded (retries while it is between documents)."""
        deadline = time.monotonic() + (wait or self.options.timeout)
        while True:
            try:
                page = tab.probe(job.doi)
                if page.get("ready") == "complete" or page.get("ct") == "application/pdf":
                    return page
            except BrowseError:
                page = None
            if time.monotonic() > deadline:
                if page:
                    return page
                raise PDFError("the page did not finish loading")
            time.sleep(0.3)

    def _settle(self, tab, job, url):
        page = self._probe(tab, job)
        if not is_login_url(page["url"]):
            return page
        # A remembered session finishes single sign-on by itself in a second or two.
        if not self._left_login(tab, 6):
            self._sign_in(tab, url)
        return self._probe(tab, job)

    def _left_login(self, tab, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(1)
            current = tab.url()
            if current and current not in EMPTY and not is_login_url(current):
                return True
        return False

    def _sign_in(self, tab, url):
        if not self.options.wait_login:
            raise LoginRequired("WashU sign-in page; tab left open: ask the user to sign in, then rerun")
        with self.login_lock:   # one sign-in at a time; it covers every tab
            if self.signed_in:
                # Another tab's sign-in finished while this one waited: open the link again.
                tab.goto(url, self.options.timeout)
                if not is_login_url(tab.url() or "about:blank"):
                    return
            self.notify(f"WashU sign-in needed in Chrome; waiting up to {self.options.login_timeout:g} s")
            try:
                tab.foreground()
            except PDFError:
                pass
            if not self._left_login(tab, self.options.login_timeout):
                raise LoginRequired(f"WashU sign-in not finished in {self.options.login_timeout:g} s; "
                                    "tab left open: ask the user to sign in, then rerun")
            self.signed_in = time.monotonic()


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
            while not stopped and len(running) < max(1, parallel):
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
        job = Job(key, library_id)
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
        else:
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

    def finish(self, job, path, via=None, *, source=None, delete_source=False):
        """Check the PDF and attach it (or keep it, without --attach). Returns a result."""
        result = {"key": job.key, "status": "ok", "bytes": path.stat().st_size}
        if via and shown(via) not in {shown(u) for u in job.urls}:
            result["via"] = urlsplit(shown(via)).hostname   # the PDF came from a link on this site
        pdf_digest(path, self.options.max_bytes)
        if self.options.title_check:
            ok, note = identity_check(job.item, path)
            result["check"] = note
            if not ok:
                raise PDFError(f"PDF does not look like this item ({note}); not attached")
        if self.options.out:
            self.options.out.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, self.options.out / f"{job.key}.pdf")
            result["path"] = str(self.options.out / f"{job.key}.pdf")
        if not self.options.attach:
            if not self.options.out:
                kept = self.pending_path(job)
                if path != kept:
                    kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    shutil.copyfile(path, kept)
                result["path"] = str(kept)
            return result
        cached = self.pending_path(job)
        if source is None and path != cached:
            # Keep the file until Zotero confirms it, so a failed attach needs no new download.
            cached.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(path, cached)
            path = cached
        result["attachment"] = self.attach(job, path)
        if source is None:
            cached.unlink(missing_ok=True)
        elif delete_source:
            Path(source).unlink(missing_ok=True)
            result["note"] = "source deleted"
        return result

    def attach(self, job, path):
        item = self.bridge.get(job.ref)   # fresh: the user may have added a PDF meanwhile
        if pdf_children(item) and not self.options.add:
            raise PDFError("a PDF was attached meanwhile; not adding another (use --add)")
        before = [c["key"] for c in item.get("children", [])]
        self.log.set(job.name, {"ref": job.ref, "before": before,
                                "sent": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        try:
            key = self.bridge.attach(job.ref, path)
        except PDFError as error:
            message = str(error).lower()
            timed_out = any(t in message for t in ("timed out", "unavailable", "unknown"))
            try:
                new = self._new_pdfs(job, before)
            except PDFError as lookup:
                raise UncertainImport("Zotero stopped answering during the import; do not retry until "
                                      f"`zb get --key {job.key} --children` shows whether it arrived") from lookup
            if len(new) == 1:
                key = new[0]
            elif not new and not timed_out:
                self.log.clear(job.name)   # Zotero refused the file: nothing was imported
                raise
            else:
                raise UncertainImport(f"import outcome is uncertain ({error}); check `zb get --key {job.key} "
                                      "--children`, then rerun with --retry-uncertain if no PDF arrived") from error
        if key not in {c["key"] for c in pdf_children(self.bridge.get(job.ref))}:
            raise UncertainImport(f"Zotero answered {key} but it is not under the item; inspect it before rerunning")
        self.log.clear(job.name)
        return key

    def _new_pdfs(self, job, before):
        return [c["key"] for c in pdf_children(self.bridge.get(job.ref)) if c["key"] not in before]

    def reconcile(self, job, earlier, retry=False):
        """An import sent by an earlier run was never confirmed. Exactly one new PDF since
        then: that was it. None: only --retry-uncertain sends it again."""
        new = self._new_pdfs(job, earlier.get("before", []))
        if len(new) == 1:
            self.log.clear(job.name)
            return new[0]
        if not new and retry:
            self.log.clear(job.name)
            return None
        raise UncertainImport(f"an import sent at {earlier.get('sent', '?')} was never confirmed "
                              f"({len(new)} new PDFs since); check `zb get --key {job.key} --children`, "
                              "then rerun with --retry-uncertain if no PDF arrived")
