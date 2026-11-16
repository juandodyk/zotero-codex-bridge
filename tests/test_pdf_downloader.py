"""Offline regression tests: no real Chrome, subscriptions, or Zotero writes."""
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
import copy
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).parents[1] / "skill/scripts"
sys.path.insert(0, str(SCRIPTS))

from zotero_pdf import cli
from zotero_pdf.browser import ChromeHistory, SystemChrome, PlaywrightChrome
from zotero_pdf.model import Job, PDFError, UncertainImport, load_manifest, public_url
from zotero_pdf.publishers import PublisherRules, discover_public, extract_pdf_urls, normalize_pdf_url
from zotero_pdf.proxy import LoginGate, LoginRequired, ProxyBrowser, ProxySession, ProxySettings, proxify
from zotero_pdf.state import Journal, atomic_json, pdf_digest, process_lock
from zotero_pdf.workflow import Bridge, Options, Runner

PDF = b"%PDF-1.7\nThis is a fixture for transport tests, not a parsed research paper.\n%%EOF\n"
URL = "https://www.publisher.example/doi/pdf/10.1234/paper"
JOB = Job(id="paper", zotero_key="PARENT01", doi="10.1234/paper", pdf_urls=(URL,))


class TemporaryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def json_file(self, data, name="manifest.json"):
        path = self.root / name
        path.write_text(json.dumps(data))
        return path


class ManifestTests(TemporaryTest):
    def entry(self, **changes):
        return {"id": "paper", "zotero_key": "PARENT01", "doi": "10.1234/paper", **changes}

    def test_versioned_and_legacy_manifests(self):
        job = load_manifest(self.json_file({"version": 1, "jobs": [self.entry()]}))[0]
        legacy = self.entry()
        legacy["citekey"] = legacy.pop("id")
        self.assertEqual(load_manifest(self.json_file([legacy]))[0], job)

    def test_normalizes_doi_and_deduplicates_urls(self):
        entry = self.entry(doi="https://doi.org/10.1234/paper", pdf_urls=[URL, URL])
        job = load_manifest(self.json_file([entry]))[0]
        self.assertEqual(job.doi, JOB.doi)
        self.assertEqual(job.pdf_urls, (URL,))

    def test_invalid_inputs_fail_before_any_actions(self):
        cases = [[], {}, {"version": 2, "jobs": [self.entry()]},
                 [self.entry(unknown=True)], [self.entry(id="../outside")],
                 [self.entry(zotero_key="bad")], [self.entry(library_id=True)],
                 [self.entry(pdf_urls="not a list")], [self.entry(pdf_urls=["file:///tmp/a.pdf"])],
                 [self.entry(pdf_urls=["https://user:password@example.com/a.pdf"])],
                 [self.entry(expected_filename="../*.pdf")],
                 [self.entry(replace_attachments=["PARENT01"])],
                 [self.entry(), self.entry()], [self.entry(), self.entry(id="different")]]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(PDFError):
                load_manifest(self.json_file(case))

    def test_changed_parent_source_or_library_changes_fingerprint(self):
        for variant in [replace(JOB, zotero_key="PARENT02"), replace(JOB, library_id=2),
                        replace(JOB, pdf_urls=(URL + "?version=2",)), replace(JOB, doi="10.1234/other")]:
            self.assertNotEqual(variant.fingerprint, JOB.fingerprint)
            self.assertNotEqual(variant.filename, JOB.filename)

    def test_cleanup_list_does_not_invalidate_existing_download(self):
        self.assertEqual(replace(JOB, replace_attachments=("OLDPDF01",)).fingerprint, JOB.fingerprint)

    def test_public_source_keeps_article_id_but_removes_session_secrets(self):
        self.assertEqual(public_url("https://e.org/pdf?id=10.1%2Fa&token=secret&download=true#x"),
                         "https://e.org/pdf?id=10.1%2Fa")


class PublisherTests(TemporaryTest):
    def test_endpoint_families(self):
        rules = PublisherRules()
        cases = {
            "10.1111/ajps.12358": "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1111/ajps.12358",
            "10.1002/test": "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/test",
            "10.1080/09692290.2015.1014927": "https://www.tandfonline.com/doi/pdf/10.1080/09692290.2015.1014927?download=true",
            "10.1086/736763": "https://www.journals.uchicago.edu/doi/pdf/10.1086/736763?download=true",
            "10.1007/s44168-022-00015-4": "https://link.springer.com/content/pdf/10.1007/s44168-022-00015-4.pdf",
            "10.1057/example": "https://link.springer.com/content/pdf/10.1057/example.pdf",
            "10.1038/s41560-024-01492-z": "https://www.nature.com/articles/s41560-024-01492-z.pdf",
            "10.1177/test": "https://journals.sagepub.com/doi/pdf/10.1177/test?download=true",
            "10.1145/test": "https://dl.acm.org/doi/pdf/10.1145/test",
        }
        for doi, expected in cases.items():
            with self.subTest(doi=doi):
                self.assertEqual(rules.urls(replace(JOB, doi=doi, pdf_urls=())), [expected])

    def test_explicit_urls_override_rules_and_epdf_readers_are_normalized(self):
        for url, expected in [
            ("https://onlinelibrary.wiley.com/doi/epdf/10.1111/a", "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1111/a"),
            ("https://www.tandfonline.com/doi/epdf/10.1080/a?needAccess=true", "https://www.tandfonline.com/doi/pdf/10.1080/a?needAccess=true&download=true"),
            ("https://www.tandfonline.com/doi/full/10.1080/13501763.2015.1008556", "https://www.tandfonline.com/doi/pdf/10.1080/13501763.2015.1008556?download=true"),
            ("https://www.tandfonline.com/doi/abs/10.1080/a", "https://www.tandfonline.com/doi/pdf/10.1080/a?download=true"),
            ("https://journals.sagepub.com/doi/full/10.1177/a", "https://journals.sagepub.com/doi/pdf/10.1177/a?download=true"),
            ("https://onlinelibrary.wiley.com/doi/full/10.1111/a", "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1111/a"),
            ("https://dl.acm.org/doi/abs/10.1145/a", "https://dl.acm.org/doi/pdf/10.1145/a"),
            ("https://www-tandfonline-com.libproxy.washu.edu/doi/full/10.1080/a", "https://www-tandfonline-com.libproxy.washu.edu/doi/pdf/10.1080/a?download=true")]:
            self.assertEqual(normalize_pdf_url(url), expected)
            self.assertEqual(PublisherRules().urls(replace(JOB, pdf_urls=(url,))), [expected])

    def test_override_rule_by_name_and_add_new_rule(self):
        path = self.json_file({"version": 1, "rules": [
            {"name": "Wiley", "doi_prefixes": ["10.1111/"], "pdf_urls": ["https://example.org/new/{suffix}.pdf"]},
            {"name": "New Press", "doi_prefixes": ["10.9999/"], "pdf_urls": ["https://new.org/{doi}.pdf"]}]})
        rules = PublisherRules(path)
        self.assertEqual(rules.urls(replace(JOB, doi="10.1111/abc", pdf_urls=())), ["https://example.org/new/abc.pdf"])
        self.assertEqual(rules.urls(replace(JOB, doi="10.9999/abc", pdf_urls=())), ["https://new.org/10.9999/abc.pdf"])

    def test_invalid_template_is_actionable(self):
        path = self.json_file({"version": 1, "rules": [
            {"name": "bad", "doi_prefixes": ["10.1234/"], "pdf_urls": ["https://example.org/{unknown}"]}]})
        with self.assertRaisesRegex(PDFError, "template"):
            PublisherRules(path)

    def test_highwire_relative_metadata_and_reference_exclusion(self):
        html = '''<meta name="citation_pdf_url" content="/paper.pdf">
            <a href="https://other.org/reference.pdf">PDF</a>
            <a href="/doi/pdf/10.1234/other">PDF</a>
            <a href="/doi/pdf/10.1234/paper2">PDF</a>
            <a href="/doi/pdf/10.1234/paper">PDF</a>'''
        self.assertEqual(extract_pdf_urls(html, "https://press.org/article/paper", JOB.doi),
                         ["https://press.org/paper.pdf", "https://press.org/doi/pdf/10.1234/paper"])

    def test_cambridge_pdf_is_selected_without_reference_or_supplement(self):
        identity = "C843990101DB9232B654E77130F88398"
        root = "https://www.cambridge.org"
        pdf = f"/core/services/aop-cambridge-core/content/view/{identity}/S0003055417000685a.pdf/article.pdf"
        html = f'<a href="{pdf}">Save PDF</a><a href="{pdf.replace("article.pdf", "sup001.pdf")}">Appendix</a>'
        self.assertEqual(extract_pdf_urls(html, root + "/core/journals/j/article/title/" + identity), [root + pdf])

    def test_public_metadata_discovery_uses_redirected_publisher_base_url(self):
        response = mock.MagicMock()
        response.read.return_value = b'<meta name="citation_pdf_url" content="/article.pdf">'
        response.headers.get_content_charset.return_value = "utf-8"
        response.geturl.return_value = "https://www.publisher.example/article"
        with mock.patch("zotero_pdf.publishers.urllib.request.urlopen") as opening:
            opening.return_value.__enter__.return_value = response
            urls = discover_public(replace(JOB, pdf_urls=()))
        self.assertEqual(urls, ["https://www.publisher.example/article.pdf"])
        self.assertNotIn("Cookie", opening.call_args.args[0].headers)

    def test_public_metadata_failures_and_response_cap_are_actionable(self):
        with mock.patch("zotero_pdf.publishers.urllib.request.urlopen", side_effect=OSError("blocked")):
            with self.assertRaisesRegex(PDFError, "Supply pdf_urls"):
                discover_public(JOB)
        response = mock.MagicMock()
        response.read.return_value = b"x" * (2 * 1024 * 1024 + 1)
        with mock.patch("zotero_pdf.publishers.urllib.request.urlopen") as opening:
            opening.return_value.__enter__.return_value = response
            with self.assertRaisesRegex(PDFError, "2 MiB"):
                discover_public(JOB)


class StateTests(TemporaryTest):
    def test_login_partial_symlink_and_oversize_are_rejected(self):
        file = self.root / "a.pdf"
        for content in [b"<html>login</html>", b"%PDF-1.7\nincomplete download"]:
            file.write_bytes(content)
            with self.assertRaises(PDFError):
                pdf_digest(file)
        file.write_bytes(PDF)
        self.assertEqual(len(pdf_digest(file)), 64)
        with self.assertRaises(PDFError):
            pdf_digest(file, 20)
        link = self.root / "link.pdf"
        link.symlink_to(file)
        with self.assertRaises(PDFError):
            pdf_digest(link)

    def test_atomic_checkpoint_survives_reload_and_failed_replace(self):
        journal = Journal(self.root)
        journal.entry(JOB)["phase"] = "downloaded"
        journal.save()
        self.assertEqual(Journal(self.root).entry(JOB)["phase"], "downloaded")
        with mock.patch("zotero_pdf.state.os.replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                atomic_json(journal.path, {"not": "written"})
        self.assertEqual(Journal(self.root).entry(JOB)["phase"], "downloaded")
        self.assertFalse(list(self.root.glob(".report.json.*")))

    def test_changed_manifest_cannot_erase_uncertain_import(self):
        journal = Journal(self.root)
        journal.entry(JOB)["phase"] = "uncertain"
        with self.assertRaisesRegex(PDFError, "interrupted"):
            journal.entry(replace(JOB, zotero_key="OTHER001"))

    def test_kernel_lock_is_released_and_excludes_competing_runs(self):
        path = self.root / "lock"
        with process_lock(path):
            with self.assertRaisesRegex(PDFError, "Another downloader"):
                with process_lock(path):
                    self.fail("should not enter")
        with process_lock(path):
            pass


class HistoryTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.history_file = self.root / "History"
        self.connection = sqlite3.connect(self.history_file)
        self.addCleanup(self.connection.close)
        self.connection.executescript('''CREATE TABLE downloads
            (id INTEGER PRIMARY KEY, target_path TEXT, state INTEGER, received_bytes INTEGER, total_bytes INTEGER);
            CREATE TABLE downloads_url_chains (id INTEGER, chain_index INTEGER, url TEXT);''')
        self.connection.commit()
        self.history = ChromeHistory(self.history_file)

    def insert(self, identity, url, path, state=1):
        self.connection.execute("INSERT INTO downloads VALUES (?,?,?,?,?)", (identity, str(path), state, len(PDF), len(PDF)))
        self.connection.execute("INSERT INTO downloads_url_chains VALUES (?,?,?)", (identity, 0, url))
        self.connection.commit()

    def test_matches_request_url_not_other_new_downloads(self):
        self.insert(1, URL, "/old.pdf")
        baseline = self.history.baseline()
        self.insert(2, "https://unrelated.org/file.pdf", "/unrelated.pdf")
        self.insert(3, URL, "/wanted.pdf")
        self.assertEqual([r[1] for r in self.history.matching(baseline, URL)], ["/wanted.pdf"])

    def test_exclusive_chrome_lock_has_read_only_rollback_fallback(self):
        self.insert(1, URL, "/wanted.pdf")
        self.connection.execute("PRAGMA locking_mode=EXCLUSIVE")
        self.connection.execute("BEGIN EXCLUSIVE")
        self.assertEqual(self.history.baseline(), 1)

    def test_system_backend_copies_only_url_matched_complete_download(self):
        wanted, other = self.root / "wanted.pdf", self.root / "other.pdf"
        backend = SystemChrome(history=self.history_file, downloads=self.root, timeout=1)
        def opening(*args, **kwargs):
            wanted.write_bytes(PDF)
            other.write_bytes(PDF + b"wrong")
            self.insert(1, "https://unrelated.org/a.pdf", other)
            self.insert(2, URL, wanted)
        with mock.patch("zotero_pdf.browser.sys.platform", "darwin"), mock.patch(
                "zotero_pdf.browser.subprocess.run", side_effect=opening) as run:
            backend.download(URL, self.root / "result.part", JOB)
        self.assertEqual((self.root / "result.part").read_bytes(), PDF)
        self.assertIn("-g", run.call_args.args[0])

    def test_two_matching_downloads_are_ambiguous(self):
        backend = SystemChrome(history=self.history_file, timeout=1)
        def opening(*args, **kwargs):
            self.insert(1, URL, self.root / "one.pdf")
            self.insert(2, URL, self.root / "two.pdf")
        with mock.patch("zotero_pdf.browser.sys.platform", "darwin"), mock.patch(
                "zotero_pdf.browser.subprocess.run", side_effect=opening):
            with self.assertRaisesRegex(PDFError, "multiple downloads"):
                backend.download(URL, self.root / "result.part", JOB)

    def test_unavailable_history_without_filename_does_not_open_chrome(self):
        backend = SystemChrome(history=self.root / "missing", timeout=0.01)
        with mock.patch("zotero_pdf.browser.sys.platform", "darwin"), mock.patch(
                "zotero_pdf.browser.subprocess.run") as run:
            with self.assertRaisesRegex(PDFError, "Cannot read"):
                backend.download(URL, self.root / "result.part", JOB)
        run.assert_not_called()

    def test_filename_fallback_waits_for_complete_pdf(self):
        backend = SystemChrome(history=self.root / "missing", downloads=self.root, timeout=1)
        def opening(*args, **kwargs):
            (self.root / "wanted.pdf").write_bytes(PDF)
            (self.root / "unrelated.pdf").write_bytes(PDF + b"wrong")
        with mock.patch("zotero_pdf.browser.sys.platform", "darwin"), mock.patch(
                "zotero_pdf.browser.subprocess.run", side_effect=opening):
            backend.download(URL, self.root / "result.part", replace(JOB, expected_filename="wanted.pdf"))
        self.assertEqual((self.root / "result.part").read_bytes(), PDF)


class FakeBrowser:
    def __init__(self):
        self.calls = []
        self.fail = False

    def discover(self, job):
        return [URL]

    def download(self, url, target, job):
        self.calls.append(url)
        if self.fail:
            raise PDFError("access denied")
        target.write_bytes(PDF)


class FakeBridge:
    def __init__(self):
        self.parent = {"key": JOB.zotero_key, "itemType": "journalArticle", "DOI": JOB.doi, "children": []}
        self.records = {}
        self.attach_count = 0
        self.trash_count = 0
        self.mode = "success"
        self.before_attach = None
        self.trash_fail = False

    def get(self, ref):
        return copy.deepcopy(self.parent if ref["key"] == self.parent["key"] else self.records[ref["key"]])

    def add_pdf(self, key="OLDPDF01", filename="old.pdf", url=None):
        item = {"key": key, "parentItem": self.parent["key"], "itemType": "attachment",
                "contentType": "application/pdf", "filename": filename}
        if url:
            item["url"] = url
        self.records[key] = item
        self.parent["children"].append(item)
        return item

    def attach(self, ref, target):
        self.attach_count += 1
        if self.before_attach:
            self.before_attach(target)
        if self.mode == "timeout-no-write":
            raise TimeoutError("request still running")
        item = self.add_pdf("NEWPDF01", target.name)
        if self.mode == "timeout-after-write":
            raise TimeoutError("created but response lost")
        return {"attachments": [item]}

    def provenance(self, ref, source):
        self.records[ref["key"]]["url"] = source

    def trash(self, ref):
        self.trash_count += 1
        if self.trash_fail:
            raise PDFError("temporary trash failure")
        item = self.records[ref["key"]]
        item["deleted"] = True
        self.parent["children"] = [c for c in self.parent["children"] if c["key"] != ref["key"]]


class WorkflowTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.journal = Journal(self.root)
        self.browser = FakeBrowser()
        self.bridge = FakeBridge()
        self.runner = Runner(self.journal, self.browser, PublisherRules(), self.bridge,
                             Options(attach=True), log=lambda message: None)

    def test_success_resume_and_no_duplicate_import_or_download(self):
        self.assertEqual(self.runner.run_job(JOB), "attached")
        self.runner.journal = Journal(self.root)
        self.assertEqual(self.runner.run_job(JOB), "attached")
        self.assertEqual((self.bridge.attach_count, len(self.browser.calls)), (1, 1))
        self.assertEqual(self.bridge.records["NEWPDF01"]["url"], URL)

    def test_existing_pdf_skips_chrome_without_local_report(self):
        self.bridge.add_pdf()
        self.assertEqual(self.runner.run_job(JOB), "skipped-existing-pdf")
        self.assertEqual(self.browser.calls, [])

    def test_checkpoint_is_durable_before_write(self):
        def before(target):
            intent = Journal(self.root).entry(JOB)
            self.assertEqual(intent["phase"], "attaching")
            self.assertEqual(intent["intent"]["filename"], target.name)
        self.bridge.before_attach = before
        self.runner.run_job(JOB)

    def test_lost_success_response_reconciles_and_never_resubmits(self):
        self.bridge.mode = "timeout-after-write"
        self.runner.run_job(JOB)
        self.runner.run_job(JOB)
        self.assertEqual(self.bridge.attach_count, 1)

    def test_unknown_outcome_blocks_automatic_retry_across_restarts(self):
        self.bridge.mode = "timeout-no-write"
        for _ in range(2):
            with self.assertRaises(UncertainImport):
                self.runner.run_job(JOB)
            self.runner.journal = Journal(self.root)
        self.assertEqual(self.bridge.attach_count, 1)

    def test_late_import_is_reconciled_after_restart(self):
        self.bridge.mode = "timeout-no-write"
        with self.assertRaises(UncertainImport):
            self.runner.run_job(JOB)
        self.bridge.add_pdf("LATEPDF1", JOB.filename)
        self.runner.journal = Journal(self.root)
        self.runner.run_job(JOB)
        self.assertEqual(self.bridge.attach_count, 1)

    def test_explicit_uncertain_retry_is_bounded(self):
        self.bridge.mode = "timeout-no-write"
        self.runner.options.retry_uncertain = True
        with self.assertRaises(UncertainImport):
            self.runner.run_job(JOB)
        self.assertEqual(self.journal.entry(JOB)["phase"], "uncertain")
        self.bridge.mode = "success"
        self.runner.run_job(JOB)
        self.assertEqual(self.bridge.attach_count, 2)

    def test_replacement_trashes_only_listed_old_pdf_after_new_exists(self):
        self.bridge.add_pdf()
        self.bridge.add_pdf("OTHERPDF", "keep.pdf")
        self.runner.options.replace = True
        job = replace(JOB, replace_attachments=("OLDPDF01",))
        self.runner.run_job(job)
        self.assertTrue(self.bridge.records["OLDPDF01"]["deleted"])
        self.assertNotIn("deleted", self.bridge.records["OTHERPDF"])
        self.runner.run_job(job)
        self.assertEqual((self.bridge.attach_count, self.bridge.trash_count), (1, 1))

    def test_old_attachment_matching_source_is_still_replaced(self):
        self.bridge.add_pdf(url=URL)
        self.runner.options.replace = True
        self.runner.run_job(replace(JOB, replace_attachments=("OLDPDF01",)))
        self.assertEqual(self.bridge.attach_count, 1)

    def test_stale_replacement_manifest_does_not_duplicate_an_existing_replacement(self):
        self.bridge.add_pdf()
        self.bridge.trash({"key": "OLDPDF01"})
        self.bridge.add_pdf("OTHERPDF", "replacement.pdf")
        self.runner.options.replace = True
        with self.assertRaisesRegex(PDFError, "already trashed"):
            self.runner.run_job(replace(JOB, replace_attachments=("OLDPDF01",)))
        self.assertEqual((self.bridge.attach_count, self.browser.calls), (0, []))

    def test_cleanup_failure_can_resume_without_another_attachment(self):
        self.bridge.add_pdf()
        self.bridge.trash_fail = True
        self.runner.options.replace = True
        job = replace(JOB, replace_attachments=("OLDPDF01",))
        with self.assertRaises(PDFError):
            self.runner.run_job(job)
        self.bridge.trash_fail = False
        self.runner.journal = Journal(self.root)
        self.runner.run_job(job)
        self.assertEqual(self.bridge.attach_count, 1)

    def test_wrong_replacement_parent_fails_before_any_download(self):
        self.bridge.add_pdf()["parentItem"] = "OTHER001"
        self.runner.options.replace = True
        with self.assertRaises(PDFError):
            self.runner.preflight([replace(JOB, replace_attachments=("OLDPDF01",))])
        self.assertEqual((self.bridge.attach_count, self.browser.calls), (0, []))

    def test_changed_parent_doi_rejected(self):
        self.bridge.parent["DOI"] = "10.1234/another"
        with self.assertRaisesRegex(PDFError, "DOI"):
            self.runner.preflight([JOB])

    def test_missing_confirmed_attachment_is_not_silently_recreated(self):
        self.runner.run_job(JOB)
        self.bridge.parent["children"] = []
        with self.assertRaisesRegex(PDFError, "missing/trashed"):
            self.runner.run_job(JOB)
        self.assertEqual(self.bridge.attach_count, 1)

    def test_corrupt_cached_file_is_redownloaded(self):
        self.runner.options.attach = False
        self.runner.run_job(JOB)
        (self.root / JOB.filename).write_text("not pdf")
        self.runner.run_job(JOB)
        self.assertEqual(len(self.browser.calls), 2)

    def test_download_failure_keeps_old_attachment_and_removes_partial(self):
        self.bridge.add_pdf()
        self.runner.options.replace = True
        self.browser.fail = True
        with self.assertRaises(PDFError):
            self.runner.run_job(replace(JOB, replace_attachments=("OLDPDF01",)))
        self.assertEqual((self.bridge.attach_count, self.bridge.trash_count), (0, 0))
        self.assertFalse(list(self.root.glob("*.part")))

    def test_download_only_needs_no_bridge(self):
        self.runner.bridge = None
        self.runner.options.attach = False
        self.runner.preflight([JOB])
        self.assertEqual(self.runner.run_job(JOB), "downloaded")

    def test_cache_rule_change_invalidates_download_only_cache(self):
        self.runner.options.attach = False
        self.runner.run_job(JOB)
        self.runner.rules = mock.Mock()
        self.runner.rules.urls.return_value = [URL + "?new=true"]
        self.runner.run_job(JOB)
        self.assertEqual(self.browser.calls, [URL, URL + "?new=true"])

    def test_download_fallback_tries_alternatives_in_order(self):
        original = self.browser.download
        def download(url, target, job):
            if url.endswith("bad"):
                raise PDFError("not accessible")
            original(url, target, job)
        self.browser.download = download
        self.runner.run_job(replace(JOB, pdf_urls=(URL + "bad", URL)))
        self.assertEqual(self.bridge.attach_count, 1)

    def test_missing_journal_still_avoids_duplicate_by_source_url(self):
        self.runner.run_job(JOB)
        self.journal.path.unlink()
        self.runner.journal = Journal(self.root)
        self.runner.run_job(JOB)
        self.assertEqual(self.bridge.attach_count, 1)

    def test_provenance_failure_resumes_without_reattaching(self):
        original = self.bridge.provenance
        self.bridge.provenance = mock.Mock(side_effect=PDFError("temporary failure"))
        with self.assertRaises(PDFError):
            self.runner.run_job(JOB)
        self.bridge.provenance = original
        self.runner.run_job(JOB)
        self.assertEqual(self.bridge.attach_count, 1)

    def test_ambiguous_late_import_never_chooses_or_deletes(self):
        self.bridge.mode = "timeout-no-write"
        with self.assertRaises(UncertainImport):
            self.runner.run_job(JOB)
        self.bridge.add_pdf("LATEPDF1", JOB.filename)
        self.bridge.add_pdf("LATEPDF2", JOB.filename)
        with self.assertRaises(UncertainImport):
            self.runner.run_job(JOB)
        self.assertEqual((self.bridge.attach_count, self.bridge.trash_count), (1, 0))

    def test_interrupt_during_import_preserves_intent_for_next_run(self):
        self.bridge.attach = mock.Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.runner.run_job(JOB)
        self.assertEqual(Journal(self.root).entry(JOB)["phase"], "attaching")
        with self.assertRaises(UncertainImport):
            self.runner.run_job(JOB)
        self.assertEqual(self.bridge.attach.call_count, 1)

    def test_library_ref_is_preserved(self):
        job = replace(JOB, library_id=4)
        calls = []
        original = self.bridge.get
        def get(ref):
            calls.append(ref)
            return original(ref)
        self.bridge.get = get
        self.runner.run_job(job)
        self.assertTrue(all(ref["libraryID"] == 4 for ref in calls))


class CLITests(TemporaryTest):
    def manifest(self):
        return self.json_file([{"id": JOB.id, "zotero_key": JOB.zotero_key,
                                "doi": JOB.doi, "pdf_urls": [URL]}])

    def test_dry_run_has_no_browser_bridge_or_filesystem_side_effects(self):
        output = self.root / "absent"
        with (mock.patch.object(cli, "Bridge") as bridge,
              mock.patch.object(cli, "SystemChrome") as browser,
              redirect_stdout(io.StringIO()) as stdout):
            code = cli.main(["--manifest", str(self.manifest()), "--output", str(output), "--dry-run", "--attach"])
        self.assertEqual(code, 0)
        self.assertFalse(output.exists())
        browser.assert_not_called()
        bridge.assert_not_called()
        self.assertEqual(json.loads(stdout.getvalue())["jobs"][0]["id"], JOB.id)

    def test_unknown_filter_and_bad_option_combinations_fail_early(self):
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["--manifest", str(self.manifest()), "--replace"])
            with self.assertRaises(SystemExit):
                cli.main(["--key", "PARENT01"])
            with self.assertRaises(SystemExit):
                cli.main(["--manifest", str(self.manifest()), "--doi", JOB.doi])
            self.assertEqual(cli.main(["--manifest", str(self.manifest()), "--only", "unknown", "--dry-run"]), 1)

    def test_json_download_only_summary_is_parseable(self):
        browser = FakeBrowser()
        browser.close = lambda: None
        with mock.patch.object(cli, "CACHE", self.root / "locks"), mock.patch.object(
                cli, "SystemChrome", return_value=browser), redirect_stdout(io.StringIO()) as stdout:
            code = cli.main(["--manifest", str(self.manifest()), "--output", str(self.root / "out"),
                             "--browser", "system", "--json"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(stdout.getvalue())["ok"])

    def test_download_only_result_reports_path_and_no_report_on_success(self):
        browser = FakeBrowser()
        browser.close = lambda: None
        with mock.patch.object(cli, "CACHE", self.root / "locks"), mock.patch.object(
                cli, "SystemChrome", return_value=browser), redirect_stdout(io.StringIO()) as stdout, \
                redirect_stderr(io.StringIO()) as stderr:
            code = cli.main(["--key", JOB.zotero_key, "--url", URL, "--output", str(self.root / "out"),
                             "--browser", "system"])
        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(stdout.getvalue().count("\n"), 1)
        summary = json.loads(stdout.getvalue())
        self.assertNotIn("report", summary)
        self.assertEqual(list(summary), ["ok", "downloaded"])
        self.assertTrue(Path(summary["downloaded"][JOB.zotero_key]).is_file())

    def test_inline_manifest_single_object_and_default_id(self):
        from zotero_pdf.model import manifest_arg
        inline = json.dumps({"zotero_key": "PARENT01", "doi": JOB.doi})
        self.assertEqual(manifest_arg(inline)[0].id, "PARENT01")
        listed = json.dumps({"jobs": [{"zotero_key": "PARENT01", "doi": JOB.doi}]})
        self.assertEqual(manifest_arg(listed)[0].id, "PARENT01")
        self.assertEqual(manifest_arg("@" + str(self.manifest()))[0].id, JOB.id)
        with self.assertRaises(PDFError):
            manifest_arg("{not json")

    def test_dry_run_is_compact_and_omits_empty_fields(self):
        with redirect_stdout(io.StringIO()) as stdout:
            cli.main(["--key", "PARENT01", "--url", URL, "--dry-run"])
        text = stdout.getvalue()
        self.assertNotIn(" ", text.strip())
        self.assertEqual(json.loads(text), {"jobs": [{"id": "PARENT01", "key": "PARENT01", "urls": [URL]}]})

    def test_optional_backend_does_not_launch_at_construction(self):
        backend = PlaywrightChrome(profile=self.root / "profile")
        self.assertIsNone(backend.context)
        backend.close()

    def test_uncertain_import_stops_remaining_jobs_and_returns_failure_json(self):
        bridge = FakeBridge()
        bridge.mode = "timeout-no-write"
        original_get = bridge.get
        def get(ref):
            if ref["key"] == "PARENT02":
                return {**bridge.parent, "key": "PARENT02"}
            return original_get(ref)
        bridge.get = get
        manifest = self.json_file([
            {"id": "one", "zotero_key": "PARENT01", "pdf_urls": [URL]},
            {"id": "two", "zotero_key": "PARENT02", "pdf_urls": [URL]}])
        browser = FakeBrowser()
        browser.close = lambda: None
        with (mock.patch.object(cli, "CACHE", self.root / "locks"),
              mock.patch.object(cli, "Bridge", return_value=bridge),
              mock.patch.object(cli, "SystemChrome", return_value=browser),
              redirect_stdout(io.StringIO()) as stdout):
            code = cli.main(["--manifest", str(manifest), "--output", str(self.root / "out"),
                             "--browser", "system", "--attach", "--json"])
        self.assertEqual(code, 1)
        summary = json.loads(stdout.getvalue())
        self.assertEqual((list(summary["failed"]), summary["not_run"]), (["one"], ["two"]))
        self.assertEqual(bridge.attach_count, 1)

    def test_compact_groups_ids_by_status(self):
        results = [{"id": "one", "status": "failed", "error": "x", "login_pending": True},
                   {"id": "two", "status": "not-run"}, {"id": "three", "status": "attached", "key": "K"}]
        self.assertEqual(cli.compact(results), {"failed": {"one": "x [login_pending]"},
                                                "not_run": ["two"], "attached": ["three"]})

    def test_installer_copies_executable_modules_rules_and_references_for_both_agents(self):
        import os
        env = {**os.environ, "CODEX_SKILLS_DIR": str(self.root / "codex skills"),
               "CLAUDE_SKILLS_DIR": str(self.root / "claude skills")}
        subprocess.run(["bash", str(SCRIPTS.parents[1] / "scripts/install-skill.sh")],
                       env=env, capture_output=True, check=True)
        for root in [self.root / "codex skills", self.root / "claude skills"]:
            installed = root / "zotero-direct"
            self.assertTrue((installed / "references/pdf-downloads.md").is_file())
            self.assertTrue((installed / "docs/API.md").is_file())
            self.assertTrue(os.access(installed / "scripts/zotero_tab_pdf.py", os.X_OK))
            completed = subprocess.run([sys.executable, str(installed / "scripts/zotero_official_pdfs.py"),
                                        "--manifest", str(self.manifest()), "--dry-run"],
                                       capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(completed.stdout)["jobs"][0]["id"], JOB.id)


class AdapterTests(unittest.TestCase):
    def test_attach_uses_library_ref_and_long_timeout(self):
        with mock.patch("zotero_bridge.call", return_value={}) as call:
            bridge = Bridge()
            ref = {"key": "PARENT01", "libraryID": 4}
            bridge.attach(ref, Path("/tmp/paper.pdf"))
        self.assertEqual(call.call_args.args[0], "item.attach")
        self.assertEqual(call.call_args.args[1]["item"], ref)
        self.assertEqual(call.call_args.kwargs["timeout"], 600)

    def test_bridge_unavailable_retains_actionable_message(self):
        import zotero_bridge
        with mock.patch("zotero_bridge.call", side_effect=zotero_bridge.BridgeError("Zotero bridge unavailable")):
            with self.assertRaisesRegex(PDFError, "unavailable"):
                Bridge().get(JOB.ref)


class PlaywrightBackendTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.api = mock.MagicMock()
        self.api.Error = type("BrowserError", (Exception,), {})
        self.modules = mock.patch.dict(sys.modules, {"playwright": mock.MagicMock(),
                                                    "playwright.sync_api": self.api})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.backend = PlaywrightChrome(profile=self.root / "automation")
        self.context = self.api.sync_playwright.return_value.start.return_value.chromium.launch_persistent_context.return_value
        self.page = self.context.new_page.return_value

    def test_download_event_saves_pdf_and_closes_owned_page(self):
        pending = self.page.expect_download.return_value.__enter__.return_value
        pending.value.save_as.side_effect = lambda path: path.write_bytes(PDF)
        self.page.goto.side_effect = self.api.Error("Download is starting")
        destination = self.root / "paper.pdf.part"
        self.backend.download(URL, destination, JOB)
        self.assertEqual(destination.read_bytes(), PDF)
        self.page.close.assert_called_once()
        self.backend.close()
        self.context.close.assert_called_once()

    def test_non_pdf_response_is_not_accepted(self):
        pending = self.page.expect_download.return_value.__enter__.return_value
        pending.value.save_as.side_effect = lambda path: path.write_bytes(b"<html>sign in</html>")
        with self.assertRaisesRegex(PDFError, "Not a PDF"):
            self.backend.download(URL, self.root / "paper.pdf.part", JOB)
        self.page.close.assert_called_once()

    def test_discovery_reads_metadata_without_opening_reader(self):
        self.page.content.return_value = '<meta name="citation_pdf_url" content="/file.pdf">'
        self.page.url = "https://publisher.org/article"
        self.assertEqual(self.backend.discover(JOB), ["https://publisher.org/file.pdf"])
        self.page.close.assert_called_once()

    def test_normal_chrome_profile_is_rejected_before_modification(self):
        profile = self.root / "userprofile"
        profile.mkdir()
        (profile / "History").touch()
        self.backend.profile = profile
        with self.assertRaisesRegex(PDFError, "dedicated"):
            self.backend.discover(JOB)
        self.assertFalse((profile / ".zotero-pdf-profile").exists())
        self.api.sync_playwright.assert_not_called()

    def test_profile_in_use_does_not_change_preferences_or_kill_browser(self):
        profile = self.backend.profile
        profile.mkdir()
        (profile / "SingletonLock").symlink_to(f"computer-{os.getpid()}")
        with self.assertRaisesRegex(PDFError, "in use"):
            self.backend.discover(JOB)
        self.assertFalse((profile / "Default/Preferences").exists())

    def test_failed_browser_launch_stops_driver(self):
        self.api.sync_playwright.return_value.start.return_value.chromium.launch_persistent_context.side_effect = RuntimeError("launch failed")
        with self.assertRaisesRegex(RuntimeError, "launch failed"):
            self.backend.discover(JOB)
        self.api.sync_playwright.return_value.start.return_value.stop.assert_called_once()

    def test_proxy_handoff_keeps_context_and_resumes_after_user_signin(self):
        now, callbacks = [0.0], {}
        session = ProxySession(self.root / "session.json", "playwright:test-profile")
        target_url = proxify(URL)
        landing = target_url.split("/doi/")[0] + "/article"
        self.page.on.side_effect = lambda event, callback: callbacks.update({event: callback})
        self.page.evaluate.return_value = False
        file = mock.Mock()
        file.save_as.side_effect = lambda path: path.write_bytes(PDF)
        calls = []
        def goto(url, **kwargs):
            calls.append(url)
            self.page.url = "https://login.microsoftonline.com/tenant"
            if len(calls) == 2:
                self.page.url = target_url
                callbacks["download"](file)
                raise self.api.Error("Download is starting")
        def waiting(milliseconds):
            now[0] += milliseconds / 1000
            if now[0] >= 2:
                self.page.url = landing
        self.page.goto.side_effect = goto
        self.page.wait_for_timeout.side_effect = waiting
        def gate(*args):
            return LoginGate(*args, notify=mock.Mock(), clock=lambda: now[0])
        browser = ProxyBrowser(self.backend, session, ProxySettings(mode="washu"))
        target = self.root / "paper.pdf.part"
        with mock.patch("zotero_pdf.browser.LoginGate", side_effect=gate):
            browser.download(URL, target, JOB)
        self.assertEqual(calls, [target_url, target_url])
        self.assertEqual(target.read_bytes(), PDF)
        self.page.bring_to_front.assert_called_once()
        self.page.fill.assert_not_called()
        self.assertEqual(session.entry["phase"], "active")

    def test_proxy_login_timeout_does_not_create_pdf_or_claim_authenticated(self):
        session = ProxySession(self.root / "session.json", "playwright:test-profile")
        now = [0.0]
        self.page.url = "https://login.microsoftonline.com/tenant"
        self.page.evaluate.return_value = False
        self.page.wait_for_timeout.side_effect = lambda milliseconds: now.__setitem__(0, now[0] + milliseconds / 1000)
        def gate(*args):
            return LoginGate(*args, notify=mock.Mock(), clock=lambda: now[0])
        target = self.root / "paper.pdf.part"
        with mock.patch("zotero_pdf.browser.LoginGate", side_effect=gate):
            with self.assertRaises(LoginRequired):
                self.backend.download_authenticated(proxify(URL), target, JOB, session, ProxySettings(login_timeout=2))
        self.assertFalse(target.exists())
        self.assertEqual(session.entry["phase"], "waiting-login")


if __name__ == "__main__":
    unittest.main()
