"""EZproxy routing and SSO handoff tests; no real login or credentials needed."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "skill/scripts"))

from zotero_pdf import cli
from zotero_pdf.chrome_tabs import ChromeTab, SCRIPT
from zotero_pdf.browser import SystemChrome
from zotero_pdf.model import Job, PDFError
from zotero_pdf.proxy import (
    DownloadCanceled, LoginGate, LoginRequired, ProxyBrowser, ProxySession,
    ProxySettings, checked_suffix, is_login_url, proxify, proxy_suffix, unproxify,
    request_aliases, same_resource_host,
)
from zotero_pdf.publishers import normalize_pdf_url

URL = "https://www.publisher-example.org/doi/pdf/10.1234/paper?download=true"
PROXY_URL = "https://www-publisher--example-org.libproxy.washu.edu/doi/pdf/10.1234/paper?download=true"
JOB = Job(id="paper", zotero_key="PARENT01", doi="10.1234/paper", pdf_urls=(URL,))
PDF = b"%PDF-1.7\nProxy transport fixture, not research paper content.\n%%EOF\n"


class ProxyURLTests(unittest.TestCase):
    def test_user_host_convention_preserves_path_query_fragment_and_port(self):
        self.assertEqual(proxify(URL), PROXY_URL)
        original = "http://a-b--c.example.org:8080/a/b?x=1&y=2#section"
        encoded = "http://a--b----c-example-org.libproxy.washu.edu:8080/a/b?x=1&y=2#section"
        self.assertEqual(proxify(original), encoded)
        self.assertEqual(unproxify(encoded), original)

    def test_no_double_proxy_including_legacy_and_root_hosts(self):
        for url in [PROXY_URL, "https://login.libproxy.washu.edu/login",
                    "https://libproxy.washu.edu/", "https://www-wiley-com.libproxy.wustl.edu/a"]:
            with self.subTest(url=url):
                self.assertIsNone(proxify(url))

    def test_proxy_domain_boundary_does_not_accept_lookalike(self):
        url = "https://evil-libproxy.washu.edu.example.org/pdf"
        self.assertIsNone(proxy_suffix(url))
        self.assertTrue(proxify(url).startswith("https://evil--libproxy-washu-edu-example-org."))

    def test_unicode_hostname_roundtrip_uses_url_punycode(self):
        encoded = proxify("https://bücher.example/a")
        self.assertIn("xn----bcher--kva-example", encoded)
        self.assertEqual(unproxify(encoded), "https://xn--bcher-kva.example/a")

    def test_invalid_suffix_and_credentials_rejected(self):
        for suffix in ["", "https://proxy.edu", "proxy.edu/path", "x:123", ".-invalid.edu"]:
            with self.subTest(suffix=suffix), self.assertRaises(PDFError):
                checked_suffix(suffix)
        with self.assertRaises(PDFError):
            proxify("https://username:password@example.org/pdf")

    def test_proxied_readers_become_direct_pdf_without_double_proxy(self):
        url = "https://onlinelibrary-wiley-com.libproxy.washu.edu/doi/epdf/10.1111/a"
        self.assertEqual(normalize_pdf_url(url),
                         "https://onlinelibrary-wiley-com.libproxy.washu.edu/doi/pdfdirect/10.1111/a")

    def test_current_washu_microsoft_and_duo_redirects_detected(self):
        for url in ["https://login.libproxy.washu.edu/login", "https://login.microsoftonline.com/tenant/oauth2",
                    "https://sts.wustl.edu/adfs/ls/", "https://api-123.duosecurity.com/frame",
                    "https://idp.washu.edu/idp/profile/SAML2/Redirect/SSO"]:
            with self.subTest(url=url):
                self.assertTrue(is_login_url(url))
        self.assertFalse(is_login_url(PROXY_URL))

    def test_washu_aliases_match_only_the_same_resource(self):
        aliases = request_aliases(PROXY_URL)
        self.assertIn(URL, aliases)
        legacy = PROXY_URL.replace("libproxy.washu.edu", "libproxy.wustl.edu")
        self.assertIn(legacy, aliases)
        self.assertTrue(same_resource_host(legacy, PROXY_URL))
        self.assertFalse(same_resource_host("https://unrelated.org/login", PROXY_URL))
        self.assertEqual(request_aliases(URL), [URL])


class TemporaryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "session.json"
        self.session = ProxySession(self.path, "system:profile-one")


class SessionTests(TemporaryTest):
    def test_checkpoint_survives_restart_but_contains_no_url_cookie_or_tokens(self):
        secret_url = PROXY_URL + "&SAMLResponse=never-store-this"
        self.session.checkpoint(secret_url, "waiting-login", tab_id="12345", baseline=42)
        raw = self.path.read_text()
        self.assertNotIn("SAMLResponse", raw)
        self.assertNotIn("never-store-this", raw)
        self.assertNotIn("publisher", raw)
        reopened = ProxySession(self.path, "system:profile-one")
        self.assertEqual(reopened.pending(secret_url)["tab_id"], "12345")
        self.assertIsNone(reopened.pending(PROXY_URL))

    def test_auth_hint_does_not_cross_profiles_or_backend(self):
        self.session.checkpoint(PROXY_URL, "waiting-login")
        for identity in ["system:profile-two", "playwright:profile-one"]:
            self.assertIsNone(ProxySession(self.path, identity).pending(PROXY_URL))

    def test_success_discards_pending_tab_and_request(self):
        self.session.checkpoint(PROXY_URL, "waiting-login", tab_id="12345", baseline=42)
        self.session.success()
        self.assertEqual(self.session.entry["phase"], "active")
        self.assertNotIn("request", self.session.entry)
        self.assertNotIn("tab_id", self.session.entry)


class GateTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.now = 0
        self.foreground, self.notify = mock.Mock(), mock.Mock()
        self.gate = LoginGate(PROXY_URL, self.session, ProxySettings(login_timeout=600), 45,
                              self.foreground, self.notify, clock=lambda: self.now)

    def test_login_wait_outlives_download_timeout_and_only_prompts_once(self):
        self.gate.tick("https://login.microsoftonline.com/tenant")
        self.now = 120
        self.assertEqual(self.gate.tick("https://sts.wustl.edu/adfs/ls/"), "wait")
        self.notify.assert_called_once()
        self.foreground.assert_called_once()
        self.assertEqual(self.session.entry["phase"], "waiting-login")

    def test_return_from_sso_retries_same_resource_once_after_navigation_settles(self):
        self.gate.tick("https://login.libproxy.washu.edu/login")
        self.now = 100
        landing = PROXY_URL.split("/doi/")[0] + "/article"
        self.assertEqual(self.gate.tick(landing), "wait")
        self.now = 101
        self.assertEqual(self.gate.tick(landing), "retry")
        self.now = 102
        self.assertEqual(self.gate.tick(landing), "wait")
        self.assertEqual(self.session.entry["phase"], "resuming")

    def test_auto_return_to_exact_pdf_does_not_submit_duplicate_request(self):
        self.gate.tick("https://login.libproxy.washu.edu/login")
        self.now = 10
        self.assertEqual(self.gate.tick(PROXY_URL), "wait")
        self.now = 11
        self.assertEqual(self.gate.tick(PROXY_URL), "wait")
        self.assertFalse(self.gate.waiting)
        self.assertFalse(self.gate.retried)

    def test_login_timeout_preserves_checkpoint_and_does_not_claim_success(self):
        self.gate.tick("https://login.libproxy.washu.edu/login")
        self.now = 601
        with self.assertRaises(LoginRequired):
            self.gate.tick("https://login.microsoftonline.com/tenant")
        self.assertEqual(self.session.entry["phase"], "waiting-login")

    def test_unobservable_tab_can_still_wait_for_url_matched_download(self):
        self.now = 3
        self.gate.tick(None)
        self.assertTrue(self.gate.waiting)
        self.notify.assert_called_once()

    def test_no_login_wait_exits_after_one_prompt_with_checkpoint(self):
        self.gate.settings.wait_for_login = False
        with self.assertRaises(LoginRequired):
            self.gate.tick("https://login.libproxy.washu.edu/login")
        self.assertEqual(self.session.entry["phase"], "waiting-login")


class Backend:
    def __init__(self):
        self.direct, self.auth = [], []
        self.failure = None
        self.auth_failure = None

    def download(self, url, target, job):
        self.direct.append(url)
        if self.failure:
            raise self.failure
        target.write_bytes(PDF)

    def download_authenticated(self, url, target, job, session, settings):
        self.auth.append(url)
        if self.auth_failure:
            raise self.auth_failure
        target.write_bytes(PDF)

    def close(self):
        pass


class RoutingTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.backend = Backend()
        self.browser = ProxyBrowser(self.backend, self.session)
        self.target = self.root / "paper.pdf.part"

    def test_on_campus_success_never_starts_proxy_or_login(self):
        self.browser.download(URL, self.target, JOB)
        self.assertEqual(self.backend.direct, [URL])
        self.assertEqual(self.backend.auth, [])

    def test_off_campus_fallback_then_reuses_proxy_for_remaining_batch(self):
        self.backend.failure = PDFError("not available without subscription")
        self.browser.download(URL, self.target, JOB)
        self.browser.download(URL + "&next=true", self.target, JOB)
        self.assertEqual(self.backend.direct, [URL])
        self.assertEqual(self.backend.auth, [PROXY_URL, PROXY_URL + "&next=true"])
        self.assertEqual(self.session.entry["phase"], "active")

    def test_forced_washu_goes_straight_to_proxy(self):
        self.browser.settings.mode = "washu"
        self.browser = ProxyBrowser(self.backend, self.session, self.browser.settings)
        self.browser.download(URL, self.target, JOB)
        self.assertEqual(self.backend.direct, [])
        self.assertEqual(self.backend.auth, [PROXY_URL])

    def test_pending_login_resumes_proxy_after_restart_without_direct_timeout(self):
        self.session.checkpoint(PROXY_URL, "waiting-login", tab_id="12345", baseline=42)
        self.browser = ProxyBrowser(self.backend, ProxySession(self.path, "system:profile-one"))
        self.browser.download(URL, self.target, JOB)
        self.assertEqual(self.backend.direct, [])
        self.assertEqual(self.backend.auth, [PROXY_URL])

    def test_recent_proxy_success_skips_direct_attempt_on_next_run(self):
        self.session.success()
        self.browser = ProxyBrowser(self.backend, ProxySession(self.path, "system:profile-one"))
        self.browser.download(URL, self.target, JOB)
        self.assertEqual(self.backend.direct, [])
        self.assertEqual(self.backend.auth, [PROXY_URL])

    def test_stale_proxy_success_tries_direct_first(self):
        self.session.success()
        self.session.entry["last_success"] = "2000-01-01T00:00:00+00:00"
        self.browser = ProxyBrowser(self.backend, self.session)
        self.browser.download(URL, self.target, JOB)
        self.assertEqual(self.backend.direct, [URL])

    def test_off_flag_overrides_pending_auto_route(self):
        self.session.checkpoint(PROXY_URL, "waiting-login")
        self.browser.settings.mode = "off"
        self.browser.download(URL, self.target, JOB)
        self.assertEqual(self.backend.auth, [])

    def test_explicit_proxied_link_is_never_double_proxied(self):
        self.browser.download(PROXY_URL, self.target, JOB)
        self.assertEqual(self.backend.auth, [PROXY_URL])

    def test_cancellation_and_coding_error_do_not_open_login(self):
        for error in [DownloadCanceled("canceled"), TypeError("bug")]:
            self.backend.failure = error
            with self.assertRaises(type(error)):
                self.browser.download(URL, self.target, JOB)
        self.assertEqual(self.backend.auth, [])


class TabTests(unittest.TestCase):
    def test_applescript_arguments_are_not_interpolated_or_executed_as_javascript(self):
        url = 'https://publisher.example/pdf?q="quoted"&v=$(touch%20/tmp/should-not-run)'
        with mock.patch("zotero_pdf.chrome_tabs.subprocess.run") as run:
            run.return_value.stdout = "ok\n"
            ChromeTab("12345").navigate(url)
        self.assertEqual(run.call_args.args[0][-1], url)
        self.assertNotIn(url, run.call_args.kwargs["input"])
        self.assertNotIn("execute javascript", SCRIPT.lower())


class NativeLoginFlowTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        history = self.root / "History"
        self.connection = sqlite3.connect(history)
        self.addCleanup(self.connection.close)
        self.connection.executescript('''CREATE TABLE downloads
            (id INTEGER PRIMARY KEY, target_path TEXT, state INTEGER, received_bytes INTEGER, total_bytes INTEGER);
            CREATE TABLE downloads_url_chains (id INTEGER, chain_index INTEGER, url TEXT);''')
        self.connection.commit()
        self.backend = SystemChrome(history=history, timeout=1)
        self.target = self.root / "result.pdf.part"

    def completed(self, url=PROXY_URL):
        source = self.root / "download.pdf"
        source.write_bytes(PDF)
        self.connection.execute("INSERT INTO downloads VALUES (1, ?, 1, ?, ?)", (str(source), len(PDF), len(PDF)))
        self.connection.execute("INSERT INTO downloads_url_chains VALUES (1, 0, ?)", (url,))
        self.connection.commit()

    def test_observed_login_wait_then_same_tab_retry_download_and_cookie_session_reuse(self):
        now, navigations = [0.0], []
        tab = mock.Mock()
        tab.id = "12345"
        tab.create.return_value = tab
        def navigate(url):
            navigations.append(url)
            if len(navigations) == 2:
                self.completed(PROXY_URL.replace("libproxy.washu.edu", "libproxy.wustl.edu"))
        tab.navigate.side_effect = navigate
        tab.status.side_effect = lambda: (
            "https://login.microsoftonline.com/tenant" if now[0] < 3 else PROXY_URL.split("/doi")[0] + "/article", False)
        def sleep(seconds):
            now[0] += seconds
        def gate(*args):
            return LoginGate(*args, notify=mock.Mock(), clock=lambda: now[0])
        browser = ProxyBrowser(self.backend, self.session, ProxySettings(mode="washu", login_timeout=60))
        with (mock.patch("zotero_pdf.browser.sys.platform", "darwin"),
              mock.patch("zotero_pdf.browser.ChromeTab", return_value=tab),
              mock.patch("zotero_pdf.browser.LoginGate", side_effect=gate),
              mock.patch("zotero_pdf.browser.time.monotonic", side_effect=lambda: now[0]),
              mock.patch("zotero_pdf.browser.time.sleep", side_effect=sleep)):
            browser.download(URL, self.target, JOB)
        self.assertGreater(now[0], self.backend.timeout)
        self.assertEqual(navigations, [PROXY_URL, PROXY_URL])
        tab.foreground.assert_called_once()
        tab.close.assert_called_once()
        self.assertEqual(self.target.read_bytes(), PDF)
        self.assertEqual(self.session.entry["phase"], "active")

    def test_restart_recovers_already_completed_download_without_new_navigation(self):
        self.session.checkpoint(PROXY_URL, "waiting-login", tab_id="12345", baseline=0)
        self.completed()
        tab = mock.Mock()
        tab.status.return_value = (PROXY_URL, False)
        browser = ProxyBrowser(self.backend, ProxySession(self.path, "system:profile-one"))
        with (mock.patch("zotero_pdf.browser.sys.platform", "darwin"),
              mock.patch("zotero_pdf.browser.ChromeTab", return_value=tab)):
            browser.download(URL, self.target, JOB)
        tab.create.assert_not_called()
        tab.navigate.assert_not_called()
        self.assertEqual(self.target.read_bytes(), PDF)


class LoginCLITests(TemporaryTest):
    def test_login_pending_pauses_batch_and_returns_exit_three(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps([
            {"id": "one", "zotero_key": "PARENT01", "pdf_urls": [URL]},
            {"id": "two", "zotero_key": "PARENT02", "pdf_urls": [URL + "&next=true"]}]))
        backend = Backend()
        backend.auth_failure = LoginRequired("finish sign-in")
        with (mock.patch.object(cli, "CACHE", self.root / "cache"),
              mock.patch.object(cli, "SystemChrome", return_value=backend),
              redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO())):
            code = cli.main(["--manifest", str(manifest), "--output", str(self.root / "out"),
                             "--browser", "system", "--proxy", "washu", "--no-login-wait", "--json"])
        self.assertEqual(code, 3)
        result = json.loads(output.getvalue())
        self.assertEqual((list(result["failed"]), result["not_run"]), (["one"], ["two"]))
        self.assertIn("[login_pending]", result["failed"]["one"])
        self.assertEqual(len(backend.auth), 1)


if __name__ == "__main__":
    unittest.main()
