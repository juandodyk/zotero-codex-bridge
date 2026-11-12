"""WashU EZproxy routing and credential-free login/session checkpoints."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit, urlunsplit

from .model import PDFError, checked_url, read_json
from .state import atomic_json

WASHU_SUFFIX = ".libproxy.washu.edu"
LEGACY_SUFFIX = ".libproxy.wustl.edu"


class LoginRequired(PDFError):
    """A human sign-in is still pending; preserve the session and pause the batch."""


class DownloadCanceled(PDFError):
    """Respect a canceled download instead of starting a proxy/login attempt."""


def checked_suffix(value):
    suffix = "." + value.strip().lower().lstrip(".")
    if not re.fullmatch(r"\.(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}", suffix):
        raise PDFError("Proxy suffix must be a DNS suffix, for example .libproxy.washu.edu")
    return suffix


def proxy_suffix(url, suffix=WASHU_SUFFIX):
    host = (urlsplit(url).hostname or "").lower()
    for candidate in dict.fromkeys((checked_suffix(suffix), WASHU_SUFFIX, LEGACY_SUFFIX)):
        if host == candidate[1:] or host.endswith(candidate):
            return candidate
    return None


def proxify(url, suffix=WASHU_SUFFIX):
    """Match the user's extension: escape '-' first, then replace '.'; no double proxy."""
    checked_url(url)
    suffix = checked_suffix(suffix)
    if proxy_suffix(url, suffix):
        return None
    parts = urlsplit(url)
    host = parts.hostname.encode("idna").decode("ascii")
    if ":" in host:
        raise PDFError("EZproxy hostname rewriting does not support IP literals")
    host = host.replace("-", "--").replace(".", "-") + suffix
    return urlunsplit((parts.scheme, host + (f":{parts.port}" if parts.port else ""),
                       parts.path, parts.query, parts.fragment))


def unproxify(url, suffix=WASHU_SUFFIX):
    found = proxy_suffix(url, suffix)
    parts = urlsplit(url)
    if not found or parts.hostname == found[1:]:
        return url
    host = parts.hostname[:-len(found)]
    # A literal hyphen is represented by two hyphens; a separator by one.
    host = host.replace("--", "\0").replace("-", ".").replace("\0", "-")
    return urlunsplit((parts.scheme, host + (f":{parts.port}" if parts.port else ""),
                       parts.path, parts.query, parts.fragment))


def same_resource_host(first, second, suffix=WASHU_SUFFIX):
    return urlsplit(unproxify(first, suffix)).hostname == urlsplit(unproxify(second, suffix)).hostname


def request_aliases(url):
    """WashU's current/legacy aliases can redirect during SSO; retain exact path/query."""
    suffix = proxy_suffix(url)
    if suffix not in {WASHU_SUFFIX, LEGACY_SUFFIX}:
        return [url]
    original = unproxify(url, suffix)
    return list(dict.fromkeys([url, proxify(original, WASHU_SUFFIX) or original,
                               proxify(original, LEGACY_SUFFIX) or original, original]))


def is_login_url(url, suffix=WASHU_SUFFIX):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in {"login.microsoftonline.com", "login.live.com", "sts.wustl.edu", "sts.washu.edu"}:
        return True
    if host.endswith((".duosecurity.com", ".duofederal.com")):
        return True
    found = proxy_suffix(url, suffix)
    if found and (host == found[1:] or host == "login" + found):
        return True
    return bool(re.search(r"(?:^|[./_-])(?:login|signin|sign-in|adfs|saml2?|shibboleth|idp)(?:$|[./_-])",
                          host + parts.path, re.I))


class ProxySession:
    """Store only routing state, request hashes and owned-tab/download IDs.

    Authentication itself lives in the chosen Chrome profile. 'active' is a
    previous successful download hint, never proof that a cookie is still valid.
    """
    def __init__(self, path, identity, suffix=WASHU_SUFFIX):
        self.path = Path(path)
        self.suffix = checked_suffix(suffix)
        self.key = hashlib.sha256((identity + self.suffix).encode()).hexdigest()
        self.data = read_json(self.path) if self.path.exists() else {"version": 1, "sessions": {}}
        if (not isinstance(self.data, dict) or self.data.get("version") != 1
                or not isinstance(self.data.get("sessions"), dict)):
            raise PDFError("Unsupported EZproxy session checkpoint; inspect ezproxy-session.json")
        self.entry = self.data["sessions"].setdefault(self.key, {})
        if not isinstance(self.entry, dict):
            raise PDFError("Invalid EZproxy session entry")

    @staticmethod
    def request_id(url):
        return hashlib.sha256(url.encode()).hexdigest()

    def pending(self, url):
        return self.entry if self.entry.get("request") == self.request_id(url) and self.entry.get("phase") in {
            "opening", "waiting-login", "resuming"} else None

    def checkpoint(self, url, phase, **values):
        self.entry.update(request=self.request_id(url), phase=phase, **values)
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_json(self.path, self.data)

    def recent_success(self, hours=6):
        """A proxy download worked recently: off campus is likely, so skip the direct attempt."""
        try:
            last = datetime.fromisoformat(self.entry.get("last_success", ""))
        except (TypeError, ValueError):
            return False
        return (datetime.now(timezone.utc) - last).total_seconds() < hours * 3600

    def success(self):
        self.entry.clear()
        self.entry.update(phase="active", last_success=datetime.now(timezone.utc).isoformat())
        self.save()


@dataclass
class ProxySettings:
    mode: str = "auto"
    suffix: str = WASHU_SUFFIX
    login_timeout: float = 600
    wait_for_login: bool = True


class LoginGate:
    """Small testable state machine; observes navigation, never login form values."""
    def __init__(self, url, session, settings, download_timeout, foreground,
                 notify=None, clock=time.monotonic):
        self.url, self.session, self.settings = url, session, settings
        self.clock, self.foreground = clock, foreground
        self.notify = notify or (lambda text: print(text, file=sys.stderr, flush=True))
        self.download_timeout = download_timeout
        self.started = clock()
        self.deadline = self.started + download_timeout
        self.login_deadline = None
        self.waiting = self.notified = False
        self.retried = False
        self.return_observed = None

    def waiting_for_login(self, observed=True):
        self.waiting = True
        if self.login_deadline is None:
            self.login_deadline = self.clock() + self.settings.login_timeout
        self.session.checkpoint(self.url, "waiting-login")
        if not self.notified:
            if self.settings.wait_for_login:
                self.notify("WashU sign-in needed in Chrome; waiting." if observed else
                            "WashU proxy download not started; complete any SSO/Duo prompt in Chrome; waiting.")
            self.foreground()
            self.notified = True
        if not self.settings.wait_for_login:
            raise LoginRequired("login pending: user must finish WashU SSO/Duo in Chrome, then rerun")

    def tick(self, current_url=None, loading=False, download_started=False):
        now = self.clock()
        if current_url and is_login_url(current_url, self.settings.suffix):
            self.return_observed = None
            if not self.waiting:
                self.waiting_for_login()
        elif self.waiting and current_url and not loading:
            if same_resource_host(current_url, self.url, self.settings.suffix) and not self.retried:
                if self.return_observed is None:
                    self.return_observed = now
                if now - self.return_observed >= 1:
                    self.waiting = False
                    self.deadline = now + self.download_timeout
                    self.session.checkpoint(self.url, "resuming")
                    if current_url != self.url:
                        self.retried = True
                        return "retry"  # Same tab, only after leaving the login flow.
        elif current_url is None and not download_started and now - self.started >= 2 and not self.notified:
            # Apple Events may be unavailable. The URL-matched download remains
            # authoritative and can still complete automatically after SSO.
            self.waiting_for_login(observed=False)
        if self.waiting:
            if now >= self.login_deadline:
                raise LoginRequired("login wait expired: user must finish WashU SSO/Duo in Chrome, then rerun")
        elif now >= self.deadline:
            raise PDFError("The proxied PDF did not finish downloading; check publisher access in Chrome")
        return "wait"


class ProxyBrowser:
    """Direct first by default, then keep the working proxy route for this batch."""
    def __init__(self, backend, session, settings=None):
        self.backend, self.session, self.settings = backend, session, settings or ProxySettings()
        self.proxy_active = self.settings.mode == "washu" or (
            self.settings.mode == "auto" and session.recent_success())

    def discover(self, job):
        can_authenticate = hasattr(self.backend, "discover_authenticated")
        if not self.proxy_active:
            try:
                urls = self.backend.discover(job)
                if urls or self.settings.mode == "off" or not can_authenticate:
                    return urls
            except LoginRequired:
                raise
            except PDFError:
                if self.settings.mode == "off" or not can_authenticate:
                    raise
        if can_authenticate:
            urls = self.backend.discover_authenticated(job, self.session, self.settings)
            self.proxy_active = bool(urls)
            return urls
        return self.backend.discover(job)

    def download(self, url, destination, job):
        proxied = proxify(url, self.settings.suffix) or url
        explicit = proxy_suffix(url, self.settings.suffix)
        use_proxy = bool(explicit or (self.settings.mode != "off" and
                                     (self.proxy_active or self.session.pending(proxied))))
        if not use_proxy:
            if self.settings.mode == "off":
                return self.backend.download(url, destination, job)
            try:
                return self.backend.download(url, destination, job)
            except (LoginRequired, DownloadCanceled):
                raise
            except (PDFError, OSError):
                destination.unlink(missing_ok=True)
        self.backend.download_authenticated(proxied, destination, job, self.session, self.settings)
        self.session.success()
        self.proxy_active = True

    def close(self):
        self.backend.close()
