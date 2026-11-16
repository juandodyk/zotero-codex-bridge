"""Data-driven publisher endpoints plus conservative landing-page extraction."""
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import urllib.request
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit, parse_qsl, urlencode

from .model import PDFError, checked_url, read_json
from .proxy import proxy_suffix, proxify, unproxify


# Atypon hosts whose landing pages map to /doi/pdf/; True adds ?download=true.
ATYPON_PDF_HOSTS = {
    "www.tandfonline.com": True, "tandfonline.com": True,
    "journals.sagepub.com": True, "www.journals.uchicago.edu": True,
    "journals.uchicago.edu": True, "dl.acm.org": False,
}


def normalize_pdf_url(url):
    checked_url(url)
    suffix = proxy_suffix(url)
    if suffix:
        original = unproxify(url, suffix)
        if original != url:
            return proxify(normalize_pdf_url(original), suffix) or url
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path
    # Atypon article pages (/doi/full|abs|epdf|reader/<doi>) map to the PDF endpoint.
    landing = re.compile(r"^/doi/(?:full|abs|epdf|reader|epub)/(?=10\.)")
    if host == "onlinelibrary.wiley.com":
        path = landing.sub("/doi/pdfdirect/", path)
    if host in ATYPON_PDF_HOSTS:
        path = landing.sub("/doi/pdf/", path)
        if "/doi/pdf/" in path and ATYPON_PDF_HOSTS[host]:
            query = dict(parse_qsl(parts.query))
            query["download"] = "true"
            return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), ""))
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


class PublisherRules:
    def __init__(self, override=None):
        rules = self._read(Path(__file__).with_name("publishers.json"))
        if override:
            rules.update(self._read(override))
        self.rules = list(rules.values())

    @staticmethod
    def _read(path):
        data = read_json(path)
        if (not isinstance(data, dict) or data.get("version") != 1
                or set(data) - {"version", "rules"} or not isinstance(data.get("rules"), list)):
            raise PDFError("Publisher rules require version: 1 and rules: []")
        result = {}
        for rule in data["rules"]:
            if (not isinstance(rule, dict) or set(rule) != {"name", "doi_prefixes", "pdf_urls"}
                    or not isinstance(rule["name"], str) or not rule["name"]
                    or not isinstance(rule["doi_prefixes"], list) or not rule["doi_prefixes"]
                    or not isinstance(rule["pdf_urls"], list)):
                raise PDFError("Each publisher rule needs name, doi_prefixes, and pdf_urls")
            if rule["name"] in result:
                raise PDFError("Duplicate publisher rule name")
            for prefix in rule["doi_prefixes"]:
                if not isinstance(prefix, str) or not prefix.startswith("10.") or "/" not in prefix:
                    raise PDFError("Publisher DOI prefixes must start with 10. and include /")
            for template in rule["pdf_urls"]:
                try:
                    checked_url(template.format(doi="10.1234/example", suffix="example", suffix_nodots="example"))
                except (KeyError, ValueError, TypeError, AttributeError) as error:
                    raise PDFError("Invalid publisher URL template; use {doi}, {suffix} or {suffix_nodots}") from error
            result[rule["name"]] = rule
        return result

    def urls(self, job):
        if job.pdf_urls:
            return list(dict.fromkeys(normalize_pdf_url(u) for u in job.pdf_urls))
        urls = []
        for rule in self.rules:
            if job.doi and any(job.doi.lower().startswith(p.lower()) for p in rule["doi_prefixes"]):
                values = {"doi": quote(job.doi, safe="/.:()-_"),
                          "suffix": quote(job.doi.split("/", 1)[1], safe="/.:()-_"),
                          "suffix_nodots": quote(job.doi.split("/", 1)[1].replace(".", ""), safe="/:()-_")}
                urls.extend(normalize_pdf_url(t.format(**values)) for t in rule["pdf_urls"])
        if not urls and job.doi and job.doi.lower().startswith("10.1016/"):
            # ScienceDirect serves a "Security verification" page to
            # script-driven tabs; never try to get past it. Point the agent at
            # the click flow instead (references/pdf-downloads.md).
            pages = [u.split("/pdfft")[0] for u in elsevier_urls(job.doi)]
            raise PDFError("script-resistant: ScienceDirect blocks script-driven tabs. Use the click flow "
                           "(Chrome extension clicks View PDF, then zotero_tab_pdf.py). Article page: "
                           + (pages[0] if pages else "https://doi.org/" + job.doi))
        return list(dict.fromkeys(urls))


def elsevier_urls(doi, timeout=15):
    """ScienceDirect PDF URLs need the article PII, which Crossref lists publicly."""
    api = "https://api.crossref.org/works/" + quote(doi, safe="/.:()-_")
    request = urllib.request.Request(api, headers={"User-Agent": "Zotero-Codex-PDFDownloader/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            message = json.loads(response.read(2 * 1024 * 1024)).get("message", {})
    except Exception:
        return []
    piis = []
    for value in message.get("alternative-id") or []:
        pii = re.sub(r"[^0-9A-Za-z]", "", str(value))
        if re.fullmatch(r"[SB]\d{4}\d{3}[\dX]\d+[\dX]?", pii, re.I) or (len(pii) == 17 and pii[0] in "SB"):
            piis.append(pii.upper())
    return [f"https://www.sciencedirect.com/science/article/pii/{pii}/pdfft?isDTMRedir=true&download=true"
            for pii in dict.fromkeys(piis)]


class PDFLinks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.metadata, self.links = [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("name", "").lower() in {"citation_pdf_url", "wkhealth_pdf_url"}:
            if attrs.get("content"):
                self.metadata.append(attrs["content"])
        elif tag == "a" and "pdf" in attrs.get("href", "").lower():
            self.links.append(attrs["href"])


def extract_pdf_urls(html, landing_url, doi=""):
    parser = PDFLinks()
    parser.feed(html)
    landing = urlsplit(landing_url)
    article_id = landing.path.rstrip("/").split("/")[-1]
    urls = []
    for relative in parser.metadata + parser.links:
        url = urljoin(landing_url, relative)
        parts = urlsplit(url)
        # Explicit citation metadata is authoritative. Other links must belong
        # to this DOI or Cambridge article ID, never reference/supplement PDFs.
        host = landing.hostname or ""
        doi_link = bool(doi and re.search(re.escape(doi) + r"(?=$|[/?#&]|\.pdf(?:$|[?#]))",
                                         unquote(url), re.I))
        own_article = (doi_link or
                       ((host == "cambridge.org" or host.endswith(".cambridge.org")) and
                        len(article_id) >= 16 and f"/view/{article_id}/" in parts.path))
        if relative not in parser.metadata and (
                parts.hostname != landing.hostname or not own_article
                or "sup00" in parts.path.lower() or "supplement" in parts.path.lower()):
            continue
        try:
            urls.append(normalize_pdf_url(url))
        except PDFError:
            continue
    return list(dict.fromkeys(urls))


def discover_public(job, timeout=15):
    """Read public citation metadata; authenticated file retrieval stays in Chrome."""
    url = job.landing_url or "https://doi.org/" + quote(job.doi, safe="/.:()-_")
    request = urllib.request.Request(url, headers={
        "User-Agent": "Zotero-Codex-PDFDownloader/1.0", "Accept": "text/html"})
    limit = 2 * 1024 * 1024
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(limit + 1)
            if len(body) > limit:
                raise PDFError("Publisher metadata page exceeds 2 MiB; supply a direct pdf_urls entry")
            charset = response.headers.get_content_charset() or "utf-8"
            urls = extract_pdf_urls(body.decode(charset, errors="replace"), response.geturl(), job.doi)
    except PDFError:
        raise
    except Exception as error:
        raise PDFError("Public publisher metadata unavailable. Supply pdf_urls or use --browser playwright "
                       "for session-based landing-page discovery") from error
    if not urls:
        raise PDFError("No article PDF link in public metadata. Supply pdf_urls or use --browser playwright")
    return urls
