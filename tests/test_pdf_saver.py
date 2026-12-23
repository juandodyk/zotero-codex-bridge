"""Offline tests for the PDF saver: no Chrome, no browse, no Zotero."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skill" / "scripts"))

import zotero_tab_pdf  # noqa: E402
from zotero_pdf import identity, saver  # noqa: E402
from zotero_pdf.downloads import ChromeDownloads  # noqa: E402
from zotero_pdf.model import (LoginRequired, PDFError, SignOnStalled, UncertainImport,  # noqa: E402
                              Verification)
from zotero_pdf.proxy import (checked_suffix, is_handoff_url, is_login_url, is_proxied, proxify,  # noqa: E402
                              proxy_suffix, unproxify, via_proxy)
from zotero_pdf.publishers import candidates, group, resolve  # noqa: E402
from zotero_pdf.saver import Fetcher, Job, NotRun, Options, Saver, fetch_all  # noqa: E402
from zotero_pdf.state import ImportLog  # noqa: E402

PDF = b"%PDF-1.7\nfixture\n%%EOF\n"
URL = "https://www.publisher-example.org/doi/pdf/10.1234/paper"
PROXY_URL = "https://www-publisher--example-org.libproxy.washu.edu/doi/pdf/10.1234/paper"
CONNECT = "https://login.libproxy.washu.edu/connect?session=s1&qurl=https%3a%2f%2fjournals.aom.org%2fdoi%2f1"


class TemporaryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)


class ProxyTests(unittest.TestCase):
    def test_host_rewriting_round_trips(self):
        self.assertEqual(proxify(URL), PROXY_URL)
        original = "http://a-b--c.example.org:8080/a/b?x=1&y=2#section"
        encoded = "http://a--b----c-example-org.libproxy.washu.edu:8080/a/b?x=1&y=2#section"
        self.assertEqual(proxify(original), encoded)
        self.assertEqual(unproxify(encoded), original)
        self.assertEqual(unproxify("https://libproxy.washu.edu/login?url=" + URL), URL)

    def test_never_proxies_twice_or_lookalikes(self):
        for url in [PROXY_URL, "https://libproxy.washu.edu/", "https://www-wiley-com.libproxy.wustl.edu/a"]:
            self.assertIsNone(proxify(url))
        self.assertIsNone(proxy_suffix("https://evil-libproxy.washu.edu.example.org/pdf"))
        with self.assertRaises(PDFError):
            checked_suffix("https://proxy.edu")
        with self.assertRaises(PDFError):
            proxify("https://user:pass@example.org/pdf")

    def test_via_proxy_and_is_proxied(self):
        self.assertEqual(via_proxy(URL), "https://libproxy.washu.edu/login?url=" + URL)
        self.assertEqual(via_proxy(PROXY_URL), PROXY_URL)
        self.assertTrue(is_proxied(PROXY_URL))
        self.assertFalse(is_proxied("https://libproxy.washu.edu/login?url=x"))
        self.assertFalse(is_proxied(URL))

    def test_sign_on_pages(self):
        for url in [CONNECT, "https://login.libproxy.washu.edu/login", "https://libproxy.washu.edu/login?url=x",
                    "https://login.microsoftonline.com/tenant/oauth2", "https://api-1.duosecurity.com/frame",
                    "https://idp.washu.edu/idp/profile/SAML2/Redirect/SSO"]:
            self.assertTrue(is_login_url(url), url)
        self.assertFalse(is_login_url(PROXY_URL))
        self.assertFalse(is_login_url("about:blank"))

    def test_the_proxys_own_pages_are_not_publishers(self):
        self.assertTrue(is_handoff_url(CONNECT))
        for url in ["https://libproxy.washu.edu/login?url=x", PROXY_URL,
                    "https://www-example-org.libproxy.washu.edu/connect", "https://example.org/connect"]:
            self.assertFalse(is_handoff_url(url), url)
        self.assertFalse(is_proxied(CONNECT))
        self.assertEqual(unproxify(CONNECT), CONNECT)


class PublisherTests(unittest.TestCase):
    def test_endpoint_first_then_doi_page_without_download_flag(self):
        self.assertEqual(candidates("10.1086/715550"), [
            "https://www.journals.uchicago.edu/doi/pdf/10.1086/715550", "https://doi.org/10.1086/715550"])
        self.assertEqual(candidates("10.2307/2118401")[0], "https://www.jstor.org/stable/pdf/2118401.pdf?acceptTC=1")
        self.assertEqual(candidates("10.9999/x"), ["https://doi.org/10.9999/x"])
        self.assertEqual(candidates("", "https://example.org/a"), ["https://example.org/a"])
        self.assertEqual(candidates(), [])
        self.assertFalse(any("download=true" in u for d in ("10.1080/a", "10.1177/b", "10.1073/c")
                             for u in candidates(d)))

    def test_doi_lookup_upgrades_http_pages_to_https(self):
        body = io.BytesIO(b'{"values":[{"type":"URL","data":{"value":"http://academic.oup.com/aler/article/15"}}]}')
        with mock.patch("zotero_pdf.publishers.urllib.request.urlopen", return_value=body):
            self.assertEqual(resolve("10.1093/aler/aht009"), "https://academic.oup.com/aler/article/15")
        with mock.patch("zotero_pdf.publishers.urllib.request.urlopen", side_effect=OSError):
            self.assertIsNone(resolve("10.1093/aler/aht009"))

    def test_groups_are_publishers(self):
        self.assertEqual(group("10.1111/a"), group("10.1002/b"))   # both Wiley
        self.assertNotEqual(group("10.1093/a"), group("10.1017/b"))
        self.assertEqual(group("", "https://www.example.org/x"), "example.org")


class IdentityTests(TemporaryTest):
    ITEM = {"title": "Geographic Localization of Knowledge Spillovers", "DOI": "10.2307/2118401",
            "creators": [{"lastName": "Jaffe"}, {"lastName": "Henderson"}], "date": "1993", "pages": "577-598"}

    def check(self, text, item=None, returncode=0):
        result = subprocess.CompletedProcess([], returncode, stdout=text, stderr="Syntax Error: broken")
        with mock.patch("zotero_pdf.identity.subprocess.run", return_value=result):
            return identity.check(item or self.ITEM, self.root / "x.pdf")

    def test_doi_passes_even_split_by_whitespace(self):
        self.assertEqual(self.check("Quarterly Journal\n doi: 10.2307/ 2118401 ..."), (True, "DOI found"))

    def test_a_longer_doi_is_not_this_doi(self):
        ok, note = self.check("doi: 10.2307/21184012 " + "lorem " * 60)
        self.assertNotEqual(note, "DOI found")

    def test_title_words(self):
        filler = " lorem" * 60
        self.assertTrue(self.check("Geographic localization of knowledge" + filler)[0])
        self.assertFalse(self.check("Something else entirely about spillovers" + filler)[0])

    def test_two_word_title_needs_both_words(self):
        item = {"title": "Trade Policy", "creators": []}
        self.assertFalse(self.check("policy" + " ipsum" * 60, item)[0])
        self.assertTrue(self.check("trade policy" + " ipsum" * 60, item)[0])

    def test_garbled_scan_passes_on_authors_and_year(self):
        ok, note = self.check("Jaffe ... Henderson ... 1993" + " xx" * 100)
        self.assertTrue(ok)
        self.assertIn("authors", note)

    def test_scan_without_text_passes_with_note_but_unreadable_pdf_fails(self):
        self.assertEqual(self.check("  "), (True, "no text layer (scan); not checked"))
        ok, note = self.check("", returncode=1)
        self.assertFalse(ok)
        self.assertIn("could not read", note)


class FakeBridge:
    def __init__(self, item):
        self.item = item
        self.attach_error = None
        self.get_error_after_attach = False
        self.attached, self.renamed = [], []

    def get(self, ref):
        if self.get_error_after_attach and self.attached:
            raise PDFError("Bridge request 'item.get' timed out after 30s.")
        return {**self.item, "children": list(self.item.get("children", []))}

    def add_child(self, filename, key="NEWPDF01"):
        self.item.setdefault("children", []).append(
            {"key": key, "itemType": "attachment", "contentType": "application/pdf", "filename": filename})

    def attach(self, ref, path):
        if self.attach_error:
            if self.attach_error.startswith("arrives"):
                self.add_child(Path(path).name)
                raise PDFError("Bridge request 'item.attach' timed out after 600s.")
            if self.attach_error.startswith("unrelated"):
                self.add_child("synced-from-elsewhere.pdf", "OTHER001")
                raise PDFError("Bridge request 'item.attach' timed out after 600s.")
            raise PDFError(self.attach_error)
        self.add_child(Path(path).name)
        self.attached.append(Path(path).name)
        return "NEWPDF01"

    def call(self, action, data):
        assert action == "attachments.rename"
        self.renamed.append(data["items"][0]["key"])
        return [{"key": data["items"][0]["key"], "status": "renamed"}]


PARENT = {"key": "PARENT01", "itemType": "journalArticle", "title": "A", "DOI": "10.1086/1"}
OLDPDF = {"key": "OLDPDF01", "itemType": "attachment", "contentType": "application/pdf"}


class SaverTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(saver, "CACHE", self.root / "cache")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = ImportLog(self.root / "imports.json")

    def saver(self, item, **options):
        self.bridge = FakeBridge(dict(item))
        return Saver(self.bridge, self.log, Options(title_check=False, **options))

    def pdf(self):
        path = self.root / "paper.pdf"
        path.write_bytes(PDF)
        return path

    def test_existing_pdf_is_skipped_before_looking_for_urls(self):
        item = {**PARENT, "DOI": "10.1016/j.x.2020.1", "children": [OLDPDF]}
        result = self.saver(item).prepare("PARENT01")
        self.assertEqual(result["status"], "skipped")
        self.assertIn("OLDPDF01", result["note"])

    def test_sciencedirect_fails_fast_and_items_need_a_doi_or_url(self):
        with self.assertRaisesRegex(PDFError, "click flow"):
            self.saver({**PARENT, "DOI": "10.1016/j.x.2020.1"}).prepare("PARENT01")
        with self.assertRaisesRegex(PDFError, "no DOI or URL"):
            self.saver({**PARENT, "DOI": ""}).prepare("PARENT01")
        with self.assertRaisesRegex(PDFError, "regular item"):
            self.saver({**PARENT, "itemType": "attachment"}).prepare("PARENT01")

    def test_files_on_disk_need_no_url(self):
        job = self.saver({**PARENT, "DOI": "10.1016/j.x.2020.1"}).prepare("PARENT01", fetch=False)
        self.assertEqual(job.urls, [])

    def test_attach_records_then_clears_the_import(self):
        s = self.saver(PARENT, attach=True)
        job = s.prepare("PARENT01")
        result = s.finish(job, self.pdf())
        self.assertEqual(result["attachment"], "NEWPDF01")
        self.assertEqual(self.log.data["items"], {})
        self.assertFalse(s.pending_path(job).exists())
        self.assertRegex(self.bridge.attached[0], r"^PARENT01-[0-9a-f]{12}\.pdf$")   # unique to the bytes
        self.assertEqual(self.bridge.renamed, ["NEWPDF01"])                            # then Zotero's name

    def test_import_that_arrives_despite_a_timeout_is_confirmed(self):
        s = self.saver(PARENT, attach=True)
        self.bridge.attach_error = "arrives late"
        job = s.prepare("PARENT01")
        self.assertEqual(s.finish(job, self.pdf())["attachment"], "NEWPDF01")
        self.assertEqual(self.log.data["items"], {})

    def test_timeout_without_a_new_pdf_is_uncertain_and_blocks_the_next_run(self):
        s = self.saver(PARENT, attach=True)
        self.bridge.attach_error = "Bridge request 'item.attach' timed out after 600s."
        job = s.prepare("PARENT01")
        with self.assertRaises(UncertainImport):
            s.finish(job, self.pdf())
        self.assertIn("user-PARENT01", self.log.data["items"])
        self.assertTrue(s.pending_path(job).exists())   # no new download needed later
        with self.assertRaises(UncertainImport):
            self.saver(PARENT, attach=True).prepare("PARENT01")
        retried = self.saver(PARENT, attach=True, retry_uncertain=True).prepare("PARENT01")
        self.assertIsInstance(retried, Job)
        self.assertEqual(retried.path, s.pending_path(job))

    def test_earlier_import_that_arrived_is_reported_not_resent(self):
        self.log.set("user-PARENT01", {"before": [], "sent": "t", "filename": "PARENT01-abc.pdf"})
        child = {**OLDPDF, "filename": "PARENT01-abc.pdf"}
        result = self.saver({**PARENT, "children": [child]}, attach=True).prepare("PARENT01")
        self.assertEqual((result["status"], result["attachment"]), ("ok", "OLDPDF01"))
        self.assertEqual(self.log.data["items"], {})

    def test_an_unrelated_new_pdf_does_not_confirm_a_lost_import(self):
        s = self.saver(PARENT, attach=True)
        self.bridge.attach_error = "unrelated sync"
        with self.assertRaises(UncertainImport):
            s.finish(s.prepare("PARENT01"), self.pdf())

    def test_unconfirmable_answer_is_uncertain(self):
        s = self.saver(PARENT, attach=True)
        job = s.prepare("PARENT01")
        self.bridge.get_error_after_attach = True
        with self.assertRaises(UncertainImport):
            s.finish(job, self.pdf())
        self.assertEqual(self.log.data["items"]["user-PARENT01"]["key"], "NEWPDF01")

    def test_retry_uncertain_keeps_the_entry_until_a_new_import_is_sent(self):
        self.log.set("user-PARENT01", {"before": [], "sent": "t", "filename": "PARENT01-abc.pdf"})
        job = self.saver(PARENT, retry_uncertain=True).prepare("PARENT01")   # download-only run
        self.assertIsInstance(job, Job)
        self.assertIn("user-PARENT01", self.log.data["items"])

    def test_open_url_overrides_the_doi_and_any_kept_pdf(self):
        s = self.saver(PARENT)
        s.keep(Job("PARENT01"), self.pdf())
        job = s.prepare("PARENT01", url="https://doi.org/10.1/right")
        self.assertEqual((job.urls, job.path, job.doi), (["https://doi.org/10.1/right"], None, ""))

    def test_source_deleted_only_if_unchanged_and_out_may_be_the_same_file(self):
        s = self.saver(PARENT, attach=True, out=self.root)
        original = self.root / "PARENT01.pdf"
        original.write_bytes(PDF)
        stamp = (original.stat().st_size, original.stat().st_mtime_ns)
        job = s.prepare("PARENT01", fetch=False)
        result = s.finish(job, original, source=(original, stamp), delete_source=True)
        self.assertEqual(result["note"], "source deleted")
        original.write_bytes(PDF)
        self.bridge.item["children"] = []
        result = s.finish(job, original, source=(original, (1, 1)), delete_source=True)
        self.assertIn("changed", result["note"])
        self.assertTrue(original.exists())

    def test_refused_file_clears_the_log(self):
        s = self.saver(PARENT, attach=True)
        self.bridge.attach_error = "Attachment file is 'text/html', not a supported PDF or EPUB"
        with self.assertRaisesRegex(PDFError, "text/html"):
            s.finish(s.prepare("PARENT01"), self.pdf())
        self.assertEqual(self.log.data["items"], {})

    def test_pdf_added_meanwhile_is_not_duplicated(self):
        s = self.saver(PARENT, attach=True)
        job = s.prepare("PARENT01")
        self.bridge.item["children"] = [OLDPDF]
        with self.assertRaisesRegex(PDFError, "meanwhile"):
            s.finish(job, self.pdf())
        self.assertEqual(self.bridge.attached, [])

    def test_failed_identity_check_does_not_attach(self):
        s = self.saver(PARENT, attach=True)
        s.options.title_check = True
        with mock.patch("zotero_pdf.saver.identity_check", return_value=(False, "title words found: 0.00")):
            with self.assertRaisesRegex(PDFError, "does not look like"):
                s.finish(s.prepare("PARENT01"), self.pdf())
        self.assertEqual(self.bridge.attached, [])

    def test_download_only_keeps_the_pdf_for_a_later_attach(self):
        s = self.saver(PARENT)
        job = s.prepare("PARENT01")
        result = s.finish(job, self.pdf())
        self.assertEqual(Path(result["path"]).read_bytes(), PDF)
        self.assertEqual(self.saver(PARENT, attach=True).prepare("PARENT01").path, Path(result["path"]))


class FakeTab:
    """Pages by URL: {"ct": ..., "links": [...], ...}; "download" marks a forced download;
    "moves_after": n goes on to "then" once the page has been read n times (about n seconds)."""
    def __init__(self, pages, log):
        self.pages, self.log, self.current = pages, log, "about:blank"
        self.closed = self.foregrounded = False
        self.reads = 0

    def goto(self, url, timeout):
        self.log.append(url)
        page = self.pages.get(url, {})
        if page.get("download"):
            return {"aborted": True}
        redirect = page.get("redirect", url)
        self.current = redirect.pop(0) if isinstance(redirect, list) else redirect   # a list: one per visit
        self.reads = 0
        return {"url": self.current, "challenge": page.get("challenge")}

    def read(self):
        page = self.pages.get(self.current, {})
        self.reads += 1
        if self.reads > page.get("moves_after", float("inf")):
            self.current, self.reads = page["then"], 0

    def probe(self, doi=""):
        self.read()
        page = self.pages.get(self.current, {})
        return {"ct": page.get("ct", "text/html"), "url": self.current, "ready": "complete",
                "links": page.get("links", []), "title": page.get("title", ""), "text": page.get("text", ""),
                "paywall": page.get("paywall", False), "field": page.get("field", False),
                "control": page.get("control", False), "blank": page.get("blank", False)}

    def url(self):
        self.read()
        return self.current

    def save_pdf(self, path):
        if self.pages.get(self.current, {}).get("ct") == "application/pdf":
            Path(str(path) + ".html").write_bytes(PDF)
            return Path(str(path) + ".html")
        return None

    def foreground(self):
        self.foregrounded = True

    def close(self):
        self.closed = True


class FetcherTests(TemporaryTest):
    def fetch(self, pages, urls, *, downloads=None, **options):
        opened, tabs = [], []
        def new_tab():
            tabs.append(FakeTab(pages, opened))
            return tabs[-1]
        options = Options(proxy=False, timeout=1, **options)
        self.alerts = []
        fetcher = Fetcher(options, downloads, notify=self.alerts.append)
        job = Job("PARENT01", item={"DOI": "10.1234/paper"}, urls=urls)
        clock = self.clock = [0.0]   # sleeping advances a fake clock
        with mock.patch("zotero_pdf.saver.ChromeTab.open", side_effect=new_tab), \
                mock.patch("zotero_pdf.saver.resolve", return_value=None), \
                mock.patch("zotero_pdf.saver.time.monotonic", side_effect=lambda: clock[0]), \
                mock.patch("zotero_pdf.saver.time.sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)):
            try:
                return fetcher.fetch(job, self.root), opened, tabs[0]
            except PDFError as error:
                return error, opened, tabs[0]

    def test_follows_the_pages_pdf_link(self):
        pages = {"https://doi.org/x": {"redirect": "https://pub.org/abs/1", },
                 "https://pub.org/abs/1": {"links": ["https://pub.org/pdf/1"]},
                 "https://pub.org/pdf/1": {"ct": "application/pdf"}}
        (path, via), opened, tab = self.fetch(pages, ["https://doi.org/x"])
        self.assertEqual(path.read_bytes(), PDF)
        self.assertEqual(via, "https://pub.org/pdf/1")
        self.assertTrue(tab.closed)

    def test_endpoint_first_then_doi_page_without_repeating_pages(self):
        pages = {"https://pub.org/pdf/1": {"redirect": "https://pub.org/abs/1"},
                 "https://pub.org/abs/1": {"links": ["https://pub.org/pdf/1"], "paywall": True},
                 "https://doi.org/x": {"redirect": "https://pub.org/abs/1"}}
        error, opened, tab = self.fetch(pages, ["https://pub.org/pdf/1", "https://doi.org/x"])
        self.assertIn("no access", str(error))
        self.assertEqual(opened.count("https://pub.org/pdf/1"), 1)

    def test_forced_download_is_found_in_chromes_record(self):
        source = self.root / "Downloads-paper.pdf"
        source.write_bytes(PDF)
        downloads = mock.Mock()
        downloads.baseline.return_value = 7
        downloads.wait.return_value = source
        pages = {"https://pub.org/abs/1": {"links": ["https://pub.org/doi/pdf/10.1/a?download=true"]},
                 "https://pub.org/doi/pdf/10.1/a?download=true": {"download": True}}
        (path, via), _, _ = self.fetch(pages, ["https://pub.org/abs/1"], downloads=downloads)
        self.assertEqual(path.read_bytes(), PDF)
        self.assertEqual(downloads.wait.call_args.args[:3],
                         (["https://pub.org/doi/pdf/10.1/a?download=true",
                           "https://pub-org.libproxy.washu.edu/doi/pdf/10.1/a?download=true"], 7, 1))
        self.assertFalse(source.exists())   # moved out of ~/Downloads

    def test_refused_navigation_moves_on_to_the_next_url(self):
        pages = {"https://doi.org/x": {"ct": "application/pdf"}}
        original = FakeTab.goto
        def goto(tab, url, timeout):
            if url == "https://pub.org/blocked":
                raise saver.BrowseError("net::ERR_BLOCKED_BY_CLIENT")
            return original(tab, url, timeout)
        with mock.patch.object(FakeTab, "goto", goto):
            (path, via), _, _ = self.fetch(pages, ["https://pub.org/blocked", "https://doi.org/x"])
        self.assertEqual(via, "https://doi.org/x")
        with mock.patch.object(FakeTab, "goto", goto):
            error, _, _ = self.fetch(pages, ["https://pub.org/blocked"])
        self.assertIn("BLOCKED", str(error))

    def test_verification_page_stops_and_keeps_the_tab(self):
        pages = {"https://pub.org/a": {"title": "Just a moment...", "text": "Checking your browser"}}
        error, _, tab = self.fetch(pages, ["https://pub.org/a"])
        self.assertIsInstance(error, Verification)
        self.assertFalse(tab.closed)
        error, _, tab = self.fetch({"https://pub.org/a": {"challenge": "cloudflare"}}, ["https://pub.org/a"])
        self.assertIsInstance(error, Verification)

    SSO = "https://login.microsoftonline.com/x"

    def test_sign_in_waits_for_the_user_then_continues(self):
        pages = {"https://pub.org/a": {"redirect": self.SSO},
                 self.SSO: {"control": True, "moves_after": 60, "then": "https://pub.org/pdf"},
                 "https://pub.org/pdf": {"ct": "application/pdf"}}
        (path, via), _, tab = self.fetch(pages, ["https://pub.org/a"])
        self.assertTrue(tab.foregrounded)
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(via, "https://pub.org/pdf")

    def test_a_failed_sign_in_stops_the_other_tabs_at_once(self):
        pages = {"https://pub.org/a": {"redirect": self.SSO}, self.SSO: {"control": True}}
        error, _, tab = self.fetch(pages, ["https://pub.org/a"], login_timeout=5)
        self.assertIsInstance(error, LoginRequired)
        self.assertFalse(tab.closed)

    def test_single_sign_on_passes_silently(self):
        pages = {"https://pub.org/a": {"redirect": self.SSO},
                 self.SSO: {"control": True, "moves_after": 3, "then": CONNECT},
                 CONNECT: {"moves_after": 1, "then": "https://pub.org/pdf"},
                 "https://pub.org/pdf": {"ct": "application/pdf"}}
        (path, via), opened, tab = self.fetch(pages, ["https://pub.org/a"])
        self.assertEqual((self.alerts, tab.foregrounded), ([], False))
        self.assertEqual(opened, ["https://pub.org/a"])

    def test_slow_single_sign_on_that_asks_nothing_does_not_alert(self):
        pages = {"https://pub.org/a": {"redirect": self.SSO},
                 self.SSO: {"moves_after": 12, "then": "https://pub.org/pdf"},
                 "https://pub.org/pdf": {"ct": "application/pdf"}}
        (path, via), _, tab = self.fetch(pages, ["https://pub.org/a"])
        self.assertEqual((self.alerts, tab.foregrounded), ([], False))

    def test_a_sign_in_form_that_appears_late_still_alerts(self):
        form = "https://login.microsoftonline.com/form"
        pages = {"https://pub.org/a": {"redirect": self.SSO},
                 self.SSO: {"moves_after": 12, "then": form},
                 form: {"control": True, "moves_after": 30, "then": "https://pub.org/pdf"},
                 "https://pub.org/pdf": {"ct": "application/pdf"}}
        (path, via), _, tab = self.fetch(pages, ["https://pub.org/a"])
        self.assertEqual((len(self.alerts), tab.foregrounded), (1, True))

    def test_empty_proxy_page_fails_that_paper_fast_without_alert(self):
        start = "https://libproxy.washu.edu/login?url=https://journals.aom.org/doi/1"
        pages = {start: {"redirect": [CONNECT, start], "blank": True}, CONNECT: {"blank": True}}
        error, opened, tab = self.fetch(pages, [start])
        self.assertIsInstance(error, SignOnStalled)   # not a StopBatch: the other papers go on
        self.assertNotIsInstance(error, saver.StopBatch)
        self.assertRegex(str(error), r"empty page for journals\.aom\.org .*does not cover")
        self.assertEqual((self.alerts, tab.foregrounded, tab.closed), ([], False, True))
        self.assertEqual(opened, [start, start])
        self.assertLess(self.clock[0], 10)

    def test_stalled_hand_off_is_retried_once(self):
        pages = {"https://pub.org/a": {"redirect": [CONNECT, "https://pub.org/pdf"]}, CONNECT: {},
                 "https://pub.org/pdf": {"ct": "application/pdf"}}
        (path, via), opened, tab = self.fetch(pages, ["https://pub.org/a"])
        self.assertEqual(via, "https://pub.org/pdf")
        self.assertEqual((self.alerts, len(opened)), ([], 2))

    def test_hand_off_that_stays_stalled_says_where(self):
        # The proxy's pages carry a "click here" button for browsers that don't forward: not a sign-in.
        pages = {"https://pub.org/a": {"redirect": CONNECT}, CONNECT: {"control": True, "title": "Connecting"}}
        error, _, tab = self.fetch(pages, ["https://pub.org/a"])
        self.assertIsInstance(error, SignOnStalled)
        self.assertIn("stopped at https://login.libproxy.washu.edu/connect (Connecting)", str(error))
        self.assertNotIn("session", str(error))
        self.assertEqual((self.alerts, tab.foregrounded), ([], False))
        self.assertLess(self.clock[0], 60)

    def test_a_password_field_on_the_proxys_own_page_is_a_sign_in(self):
        page = "https://login.libproxy.washu.edu/login"
        pages = {"https://pub.org/a": {"redirect": page}, page: {"field": True, "control": True}}
        error, _, tab = self.fetch(pages, ["https://pub.org/a"], login_timeout=5)
        self.assertIsInstance(error, LoginRequired)
        self.assertTrue(tab.foregrounded)

    def test_sign_in_that_ends_at_a_dead_hand_off_is_finished(self):
        start = "https://libproxy.washu.edu/login?url=https://journals.aom.org/doi/1"
        pages = {start: {"redirect": [self.SSO, start], "blank": True}, CONNECT: {"blank": True},
                 self.SSO: {"control": True, "moves_after": 20, "then": CONNECT}}
        error, _, tab = self.fetch(pages, [start])
        self.assertIsInstance(error, SignOnStalled)
        self.assertEqual(len(self.alerts), 1)
        self.assertLess(self.clock[0], 40)   # not the 300 s sign-in wait

    def test_a_stalled_link_does_not_hide_the_next_url(self):
        pages = {"https://pub.org/a": {"redirect": CONNECT}, CONNECT: {"blank": True},
                 "https://doi.org/x": {"ct": "application/pdf"}}
        (path, via), _, _ = self.fetch(pages, ["https://pub.org/a", "https://doi.org/x"])
        self.assertEqual(via, "https://doi.org/x")

    def test_a_pdf_whose_url_looks_like_a_login_is_still_a_pdf(self):
        pages = {"https://pub.org/files/login.pdf": {"ct": "application/pdf"}}
        (path, via), _, tab = self.fetch(pages, ["https://pub.org/files/login.pdf"])
        self.assertFalse(tab.foregrounded)

    def test_sign_in_without_waiting_leaves_the_tab(self):
        pages = {"https://pub.org/a": {"redirect": self.SSO}, self.SSO: {"control": True}}
        error, _, tab = self.fetch(pages, ["https://pub.org/a"], wait_login=False)
        self.assertIsInstance(error, LoginRequired)
        self.assertFalse(tab.closed)


class FetchAllTests(unittest.TestCase):
    def jobs(self, *dois):
        return [Job(f"KEY{i:05d}", item={"DOI": doi}, urls=["https://doi.org/" + doi]) for i, doi in enumerate(dois)]

    def test_one_tab_per_publisher(self):
        active, peak, lock = {}, {}, threading.Lock()
        class Slow:
            def fetch(self, job, workdir):
                with lock:
                    active[job.group] = active.get(job.group, 0) + 1
                    peak[job.group] = max(peak.get(job.group, 0), active[job.group])
                time.sleep(0.05)
                with lock:
                    active[job.group] -= 1
                return Path("/x"), "u"
        jobs = self.jobs("10.1111/a", "10.1002/b", "10.1093/c", "10.1017/d")
        results = list(fetch_all(jobs, Slow(), None, 3))
        self.assertEqual(len(results), 4)
        self.assertEqual(max(peak.values()), 1)

    def test_stop_batch_leaves_the_rest_not_run(self):
        class Login:
            def fetch(self, job, workdir):
                raise LoginRequired("sign in")
        results = list(fetch_all(self.jobs("10.1111/a", "10.1093/b", "10.1017/c"), Login(), None, 1))
        self.assertIsInstance(results[0][3], LoginRequired)
        self.assertTrue(all(isinstance(r[3], NotRun) for r in results[1:]))

    def test_halt_stops_new_papers(self):
        class Fine:
            def fetch(self, job, workdir):
                return Path("/x"), "u"
        results = list(fetch_all(self.jobs("10.1111/a", "10.1093/b"), Fine(), None, 1, halt=lambda: "uncertain"))
        self.assertTrue(all(isinstance(r[3], NotRun) for r in results))


class DownloadsTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.history = self.root / "History"
        self.db = sqlite3.connect(self.history)
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE downloads (id INTEGER PRIMARY KEY, target_path TEXT, state INTEGER,
                                   received_bytes INTEGER, total_bytes INTEGER, start_time INTEGER);
                                 CREATE TABLE downloads_url_chains (id INTEGER, chain_index INTEGER, url TEXT);""")
        self.downloads = ChromeDownloads(self.history)

    def insert(self, identity, url, path, state=1, age=0):
        start = int((time.time() - age + 11644473600) * 1_000_000)
        self.db.execute("INSERT INTO downloads VALUES (?,?,?,?,?,?)", (identity, str(path), state, 10, 10, start))
        self.db.execute("INSERT INTO downloads_url_chains VALUES (?,?,?)", (identity, 0, url))
        self.db.commit()

    def test_finds_the_new_download_for_the_link(self):
        wanted = self.root / "a.pdf"
        wanted.write_bytes(PDF)
        self.insert(1, PROXY_URL, "/old.pdf")
        baseline = self.downloads.baseline()
        self.insert(2, "https://other.org/x.pdf", "/x.pdf")
        self.insert(3, PROXY_URL + "?download=true", wanted)
        self.assertEqual(self.downloads.wait([PROXY_URL + "?download=true"], baseline, 1), wanted)
        with self.assertRaisesRegex(PDFError, "another tab"):
            self.downloads.wait([PROXY_URL + "?download=true"], baseline, 1, claim=lambda identity: False)

    def test_two_matching_downloads_are_refused(self):
        self.insert(1, PROXY_URL, "/a.pdf")
        self.insert(2, PROXY_URL, "/b.pdf")
        with self.assertRaisesRegex(PDFError, "several"):
            self.downloads.wait([PROXY_URL], 0, 1)

    def test_no_download_returns_none(self):
        with mock.patch("zotero_pdf.downloads.time.monotonic", side_effect=[0, 0, 26, 26]), \
                mock.patch("zotero_pdf.downloads.time.sleep"):
            self.assertIsNone(self.downloads.wait([PROXY_URL], 0, 30))

    def test_recent_match_must_be_fresh_and_unique(self):
        fresh, stale = self.root / "fresh.pdf", self.root / "stale.pdf"
        fresh.write_bytes(PDF)
        stale.write_bytes(PDF)
        self.insert(1, "https://pdf.example/S0001", stale, age=5 * 3600)
        self.insert(2, "https://pdf.example/S0001", fresh)
        self.assertEqual(self.downloads.recent("S0001"), fresh)
        self.insert(3, "https://pdf.example/S0001?again", fresh)
        with self.assertRaisesRegex(PDFError, "2 recent"):
            self.downloads.recent("S0001")


class CLITests(unittest.TestCase):
    def test_lines_and_exit_codes(self):
        results = [{"key": "AAAAAAAA", "status": "ok", "bytes": 600000, "via": "pub.org", "attachment": "BBBBBBBB",
                    "check": "DOI found"},
                   {"key": "CCCCCCCC", "status": "failed", "error": "sign in", "login": True},
                   {"key": "DDDDDDDD", "status": "not run", "error": "stopped (sign in)"}]
        with mock.patch.object(zotero_tab_pdf, "run", return_value=results), redirect_stdout(io.StringIO()) as out:
            code = zotero_tab_pdf.main(["--key", "AAAAAAAA", "CCCCCCCC", "DDDDDDDD", "--attach"])
        self.assertEqual(code, 3)
        self.assertEqual(out.getvalue().splitlines(), [
            "AAAAAAAA ok 0.6MB via pub.org attached BBBBBBBB (DOI found)",
            "CCCCCCCC FAILED: sign in",
            "DDDDDDDD not run: stopped (sign in)"])

    def test_one_key_options(self):
        with redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            zotero_tab_pdf.main(["--key", "AAAAAAAA", "BBBBBBBB", "--open", "https://doi.org/10.1/x"])


if __name__ == "__main__":
    unittest.main()
