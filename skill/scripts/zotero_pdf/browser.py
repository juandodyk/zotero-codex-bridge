"""Two retrieval backends. Neither reads cookies or exports browser credentials."""
from contextlib import closing
import fnmatch
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlsplit

from .chrome_tabs import ChromeTab
from .model import PDFError
from .publishers import discover_public, extract_pdf_urls
from .proxy import (DownloadCanceled, LoginGate, LoginRequired, is_login_url, proxify,
                    request_aliases, same_resource_host, unproxify)
from .state import atomic_json, pdf_digest


def chrome_history():
    root = Path.home() / "Library/Application Support/Google/Chrome"
    try:
        profile = json.loads((root / "Local State").read_text())["profile"]["last_used"]
    except (OSError, ValueError, KeyError, TypeError):
        profile = "Default"
    if not isinstance(profile, str) or Path(profile).name != profile:
        raise PDFError("Invalid Chrome profile; specify --chrome-history")
    return root / profile / "History"


class ChromeHistory:
    """Read only new download rows for the requested URL, never browsing history.

    Chrome sometimes keeps an exclusive rollback-journal lock. For that case
    only, immutable read-only connections read committed main-file snapshots.
    WAL databases require ordinary read-only access; ignoring their WAL could
    misattribute downloads. Transient read/schema errors are retried by caller.
    """
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()

    def query(self, sql, params=()):
        if not self.path.is_file():
            raise PDFError("Chrome download history unavailable; use --chrome-history or --browser playwright")
        uri = self.path.as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as connection:
                return connection.execute(sql, params).fetchall()
        except sqlite3.OperationalError as error:
            if "locked" not in str(error).lower() or Path(str(self.path) + "-wal").exists():
                raise
            with closing(sqlite3.connect(uri + "&immutable=1", uri=True, timeout=0)) as connection:
                return connection.execute(sql, params).fetchall()

    def baseline(self):
        return self.query("SELECT COALESCE(MAX(id), 0) FROM downloads")[0][0]

    def matching(self, after, url):
        urls = request_aliases(url)
        placeholders = ",".join("?" for _ in urls)
        return self.query(f"""SELECT DISTINCT d.id, d.target_path, d.state,
            d.received_bytes, d.total_bytes FROM downloads d
            JOIN downloads_url_chains u ON u.id = d.id
            WHERE d.id > ? AND u.url IN ({placeholders}) ORDER BY d.id""", (after, *urls))


class SystemChrome:
    def __init__(self, *, history=None, downloads=None, timeout=45, foreground=False,
                 max_bytes=100 * 1024 * 1024):
        self.history = ChromeHistory(history or chrome_history())
        self.downloads = Path(downloads or Path.home() / "Downloads").expanduser()
        self.timeout, self.foreground, self.max_bytes = timeout, foreground, max_bytes

    def discover(self, job):
        return discover_public(job, timeout=min(self.timeout, 15))

    def download(self, url, destination, job):
        return self._download(url, destination, job)

    def download_authenticated(self, url, destination, job, session, settings):
        return self._download(url, destination, job, session, settings)

    def _download(self, url, destination, job, session=None, settings=None):
        if sys.platform != "darwin":
            raise PDFError("--browser system requires macOS; use --browser playwright")
        fallback, baseline = False, None
        try:
            baseline = self.history.baseline()
        except (sqlite3.Error, PDFError):
            if not job.expected_filename:
                raise PDFError("Cannot read Chrome downloads. Specify expected_filename and --downloads-dir, "
                               "a readable --chrome-history, or use --browser playwright") from None
            fallback = True
        if fallback:
            if not self.downloads.is_dir():
                raise PDFError("--downloads-dir does not exist")
            before = self._files(job.expected_filename)
        else:
            before = None
        tab, gate, pending = None, None, None
        if session:
            pending = dict(session.pending(url) or {})
            if pending and not fallback and type(pending.get("baseline")) is int:
                baseline = min(baseline, pending["baseline"])
                try:
                    rows = self.history.matching(baseline, url)
                except sqlite3.Error:
                    rows = []
                if len(rows) > 1:
                    raise PDFError("Multiple downloads match the pending proxy request")
                if rows and rows[0][2] == 1:
                    source = Path(rows[0][1])
                    if source.is_absolute() and source.is_file() and not source.is_symlink():
                        shutil.copyfile(source, destination)
                        pdf_digest(destination, self.max_bytes)
                        if pending.get("tab_id"):
                            try:
                                finished_tab = ChromeTab(pending["tab_id"])
                                current, _ = finished_tab.status()
                                if (same_resource_host(current, url, settings.suffix)
                                        or is_login_url(current, settings.suffix)):
                                    finished_tab.close()
                            except PDFError:
                                pass
                        return  # Recover a completed download without opening another tab.
            if pending and pending.get("tab_id"):
                try:
                    tab = ChromeTab(pending["tab_id"])
                    current, _ = tab.status()
                    if (current not in {"about:blank", "chrome://newtab/", "chrome://newtab"}
                            and not same_resource_host(current, url, settings.suffix)
                            and not is_login_url(current, settings.suffix)):
                        tab = None  # The user repurposed it; create a new owned tab.
                except PDFError:
                    tab = None
            if not tab:
                try:
                    tab = ChromeTab().create()
                except PDFError:
                    tab = None  # Permission-free fallback still watches exact download URLs.
            session.checkpoint(url, "opening", tab_id=tab.id if tab else None, baseline=baseline)
            def foreground():
                if tab:
                    tab.foreground()
                else:
                    subprocess.run(["open", "-a", "Google Chrome"], timeout=10, check=True, capture_output=True)
            gate = LoginGate(url, session, settings, self.timeout, foreground)
        keep_tab = False
        try:
            if tab:
                current, is_loading = tab.status()
                if (not pending or str(pending.get("tab_id")) != tab.id
                        or (current in {"about:blank", "chrome://newtab/", "chrome://newtab"} and not is_loading)):
                    tab.navigate(url)
                elif pending.get("phase") == "waiting-login":
                    current, loading = tab.status()
                    if not is_login_url(current, settings.suffix):
                        gate.waiting = True
                        gate.login_deadline = time.monotonic() + settings.login_timeout
            else:
                command = ["open", *([] if self.foreground else ["-g"]), "-a", "Google Chrome", url]
                subprocess.run(command, check=True, timeout=10, capture_output=True)
            return self._wait_download(url, destination, job, fallback, baseline, before, gate, tab)
        except (LoginRequired, KeyboardInterrupt):
            keep_tab = True
            raise
        finally:
            if tab and not keep_tab:
                try:
                    tab.close()
                except PDFError:
                    pass

    def _wait_download(self, url, destination, job, fallback, baseline, before, gate=None, tab=None):
        deadline = time.monotonic() + self.timeout
        stable = None
        next_observation = 0
        current_url, loading = ("about:blank", True) if tab else (None, False)
        while gate or time.monotonic() < deadline:
            download_started = False
            if fallback:
                now = self._files(job.expected_filename)
                candidates = [p for p, stat in now.items() if stat != before.get(p)]
                if len(candidates) > 1:
                    raise PDFError("Multiple downloads match expected_filename; narrow the pattern and retry")
                source = candidates[0] if candidates else None
                download_started = bool(source)
            else:
                try:
                    rows = self.history.matching(baseline, url)
                except sqlite3.Error:
                    # Do not downgrade to an unrelated filesystem candidate.
                    rows = []
                if len(rows) > 1:
                    raise PDFError("Chrome started multiple downloads for this URL; cannot safely choose")
                source = None
                if rows:
                    download_started = True
                    _, path, state, received, total = rows[0]
                    if state == 2:
                        raise DownloadCanceled("Chrome download was canceled")
                    if state == 3:
                        raise PDFError("Chrome interrupted the download; check institutional access in Chrome")
                    if state == 1 and path and received > 0 and (not total or received >= total):
                        source = Path(path)
            if source and source.is_absolute() and source.is_file() and not source.is_symlink():
                stamp = (str(source), source.stat().st_size, source.stat().st_mtime_ns)
                if stable == stamp and not Path(str(source) + ".crdownload").exists():
                    shutil.copyfile(source, destination)
                    pdf_digest(destination, self.max_bytes)
                    return
                stable = stamp
            if (tab and gate and not download_started and not loading
                    and self._save_inline_pdf(tab, current_url, url, gate.settings.suffix, destination)):
                return
            if gate:
                if tab and time.monotonic() >= next_observation:
                    try:
                        current_url, loading = tab.status()
                    except PDFError as error:
                        raise LoginRequired("The tracked Chrome login tab was closed; rerun to reopen it") from error
                    if (current_url not in {"about:blank", "chrome://newtab/", "chrome://newtab"}
                            and not same_resource_host(current_url, url, gate.settings.suffix)
                            and not is_login_url(current_url, gate.settings.suffix)):
                        raise LoginRequired("The tracked Chrome tab navigated away from the proxy/login flow; "
                                            "it was retained. Rerun to create a new login tab")
                    next_observation = time.monotonic() + 1
                if gate.tick(current_url, loading, download_started) == "retry" and tab:
                    tab.navigate(url)
            time.sleep(0.25)
        raise PDFError(f"Chrome did not complete this URL's download in {self.timeout:g}s. "
                       "Check campus/VPN access, download prompts, or use --foreground. "
                       "No unrelated PDF was selected")

    def _save_inline_pdf(self, tab, current_url, url, suffix, destination):
        """Chrome shows many publisher PDFs inline instead of downloading them.

        When the owned tab has settled on the requested resource's host (not a
        login page), ask Chrome to save the document and accept it only if the
        bytes are a real PDF. Attempts are throttled per tab.
        """
        now = time.monotonic()
        if not current_url or current_url in {"about:blank", "chrome://newtab/", "chrome://newtab"}:
            return False
        if is_login_url(current_url, suffix) or not same_resource_host(current_url, url, suffix):
            self._inline_seen = None
            return False
        seen = getattr(self, "_inline_seen", None)
        if not seen or seen[0] != (tab.id, current_url):
            self._inline_seen = ((tab.id, current_url), now, 0.0)
            return False
        _, first, last_try = seen
        if now - first < 3 or now - last_try < 3:
            return False
        self._inline_seen = ((tab.id, current_url), first, now)
        stem = destination.with_name(destination.stem + ".inline")
        for old in destination.parent.glob(stem.name + "*"):
            old.unlink(missing_ok=True)
        try:
            tab.save(str(stem))
        except PDFError:
            return False
        for _ in range(40):  # Chrome writes asynchronously.
            saved = [p for p in destination.parent.glob(stem.name + "*") if p.is_file()]
            if saved and not any(p.name.endswith(".crdownload") for p in saved):
                break
            time.sleep(0.25)
        ok = False
        for candidate in sorted(destination.parent.glob(stem.name + "*")):
            if not ok and candidate.is_file():
                try:
                    with open(candidate, "rb") as handle:
                        is_pdf = handle.read(5) == b"%PDF-"
                    if is_pdf:
                        shutil.copyfile(candidate, destination)
                        pdf_digest(destination, self.max_bytes)
                        ok = True
                except (OSError, PDFError):
                    destination.unlink(missing_ok=True)
            if candidate.is_dir():
                shutil.rmtree(candidate, ignore_errors=True)  # "complete" saves add a _files dir
            else:
                candidate.unlink(missing_ok=True)
        return ok

    def _files(self, pattern):
        files = {}
        for path in self.downloads.iterdir():
            if fnmatch.fnmatch(path.name, pattern) and path.is_file() and not path.is_symlink():
                stat = path.stat()
                files[path.resolve()] = (stat.st_mtime_ns, stat.st_size)
        return files

    def close(self):
        pass  # Never close or navigate existing user tabs.


class PlaywrightChrome:
    def __init__(self, *, profile, timeout=45, max_bytes=100 * 1024 * 1024):
        self.profile = Path(profile).expanduser().resolve()
        self.timeout, self.max_bytes = timeout, max_bytes
        self.driver = self.context = None

    def _start(self):
        if self.context:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as error:
            raise PDFError("Install optional browser support: python3 -m pip install playwright") from error
        # Never edit the user's normal Chrome profile or one currently in use.
        if (self.profile.name == "Default" or (self.profile / "Local State").exists()
                or (self.profile / "History").exists() or (self.profile / "Preferences").exists()):
            # Our own persisted root also has Local State after its first run.
            if not (self.profile / ".zotero-pdf-profile").exists():
                raise PDFError("--profile must be a dedicated automation directory, not your normal Chrome profile")
        lock = self.profile / "SingletonLock"
        if lock.is_symlink() or lock.exists():
            try:
                pid = int(os.readlink(lock).rsplit("-", 1)[1])
                if pid <= 0:
                    raise ValueError("invalid pid")
                os.kill(pid, 0)
            except ProcessLookupError:
                pass  # Chromium itself recovers its stale singleton lock.
            except (OSError, ValueError, IndexError):
                raise PDFError("Automation Chrome profile is locked; inspect/close that automation window first") from None
            else:
                raise PDFError("Automation Chrome profile is in use; close that automation window first")
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.profile / ".zotero-pdf-profile").touch()
        preferences = self.profile / "Default/Preferences"
        preferences.parent.mkdir(parents=True, exist_ok=True)
        prefs = json.loads(preferences.read_text()) if preferences.exists() else {}
        prefs.setdefault("plugins", {})["always_open_pdf_externally"] = True
        atomic_json(preferences, prefs)
        self.driver = sync_playwright().start()
        try:
            self.context = self.driver.chromium.launch_persistent_context(
                str(self.profile), channel="chrome", headless=False, accept_downloads=True)
            self.context.set_default_timeout(self.timeout * 1000)
        except Exception:
            self.driver.stop()
            self.driver = None
            raise

    def discover(self, job):
        self._start()
        page = self.context.new_page()
        try:
            page.goto(job.landing_url or "https://doi.org/" + job.doi,
                      wait_until="domcontentloaded", timeout=self.timeout * 1000)
            return extract_pdf_urls(page.content(), page.url, job.doi)
        finally:
            page.close()

    def download(self, url, destination, job):
        self._start()
        from playwright.sync_api import Error
        page = self.context.new_page()
        try:
            # Real download events avoid parsing PDF-reader HTML as PDF bytes.
            with page.expect_download(timeout=self.timeout * 1000) as pending:
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
                except Error as error:
                    if "Download is starting" not in str(error):
                        raise
            pending.value.save_as(destination)
            pdf_digest(destination, self.max_bytes)
        except Error as error:
            raise PDFError("Publisher PDF download failed in automation Chrome; check access in that profile") from error
        finally:
            page.close()

    def _authenticated_page(self, url, session, settings, destination=None, job=None):
        self._start()
        from playwright.sync_api import Error
        page = self.context.new_page()
        downloads = []
        page.on("download", downloads.append)
        session.checkpoint(url, "opening", tab_id=None, baseline=None)
        gate = LoginGate(url, session, settings, self.timeout, page.bring_to_front)
        def navigate():
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
            except Error as error:
                if "Download is starting" not in str(error) and "Timeout" not in type(error).__name__:
                    raise PDFError("Proxy navigation failed in automation Chrome") from error
        try:
            navigate()
            while True:
                if downloads and destination is not None:
                    downloads[0].save_as(destination)
                    pdf_digest(destination, self.max_bytes)
                    return None
                current = page.url
                loading = page.evaluate("document.readyState === 'loading'")
                if (destination is None and not is_login_url(current, settings.suffix)
                        and same_resource_host(current, url, settings.suffix) and not loading):
                    return [unproxify(u, settings.suffix) for u in extract_pdf_urls(page.content(), current, job.doi)]
                if gate.tick(current, loading, bool(downloads)) == "retry":
                    navigate()
                page.wait_for_timeout(250)
        finally:
            page.close()

    def download_authenticated(self, url, destination, job, session, settings):
        return self._authenticated_page(url, session, settings, destination, job)

    def discover_authenticated(self, job, session, settings):
        url = job.landing_url or "https://doi.org/" + job.doi
        # DOI resolution belongs outside EZproxy; the publisher landing page
        # must be known before host rewriting.
        if urlsplit(url).hostname in {"doi.org", "dx.doi.org"}:
            self._start()
            page = self.context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
                url = page.url
                if is_login_url(url, settings.suffix):
                    raise PDFError("DOI resolution reached a login service; supply the publisher's landing_url")
            finally:
                page.close()
        return self._authenticated_page(proxify(url, settings.suffix) or url, session, settings, job=job)

    def close(self):
        if self.context:
            self.context.close()
        if self.driver:
            self.driver.stop()
