"""WashU EZproxy URLs: routing through the proxy and recognizing the pages of single sign-on."""
import re
from urllib.parse import urlsplit, urlunsplit

from .model import PDFError, checked_url

WASHU_SUFFIX = ".libproxy.washu.edu"
LEGACY_SUFFIX = ".libproxy.wustl.edu"
PROXY_LOGIN = "https://libproxy.washu.edu/login?url="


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


def is_proxy_page(url, suffix=WASHU_SUFFIX):
    """One of the proxy's own pages (libproxy..., login.libproxy...), not a publisher's page behind it."""
    host, found = (urlsplit(url).hostname or "").lower(), proxy_suffix(url, suffix)
    return bool(found) and host in {found[1:], "login" + found}


def proxify(url, suffix=WASHU_SUFFIX):
    """Rewrite the host as the WashU proxy does: escape '-' first, then replace '.'; never twice."""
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
    if url.startswith(PROXY_LOGIN):
        url = url[len(PROXY_LOGIN):]
    found = proxy_suffix(url, suffix)
    parts = urlsplit(url)
    if not found or is_proxy_page(url, suffix):
        return url
    host = parts.hostname[:-len(found)]
    # A literal hyphen is represented by two hyphens; a separator by one.
    host = host.replace("--", "\0").replace("-", ".").replace("\0", "-")
    return urlunsplit((parts.scheme, host + (f":{parts.port}" if parts.port else ""),
                       parts.path, parts.query, parts.fragment))


def via_proxy(url):
    """Open url through the proxy's login entry point, which starts or reuses the session."""
    return url if (url.startswith(PROXY_LOGIN) or proxy_suffix(url)) else PROXY_LOGIN + url


def is_proxied(url):
    return bool(proxy_suffix(url)) and not is_proxy_page(url)


def is_handoff_url(url):
    """The proxy's /connect page, which it opens only after the sign-in succeeded."""
    return is_proxy_page(url) and urlsplit(url).path == "/connect"


def is_login_url(url, suffix=WASHU_SUFFIX):
    """A page of the sign-on route: identity providers and the proxy's own pages. Most pass by
    themselves, so this does not mean that the user has something to do (see saver.asks_user)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in {"login.microsoftonline.com", "login.live.com", "sts.wustl.edu", "sts.washu.edu"}:
        return True
    if host.endswith((".duosecurity.com", ".duofederal.com")):
        return True
    if is_proxy_page(url, suffix):
        return True
    return bool(re.search(r"(?:^|[./_-])(?:login|signin|sign-in|adfs|saml2?|shibboleth|idp)(?:$|[./_-])",
                          host + parts.path, re.I))
