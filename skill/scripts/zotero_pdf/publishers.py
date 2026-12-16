"""Where to look for a paper's PDF: known PDF endpoints by DOI prefix, then the DOI's page.

publishers.json endpoints have no ?download=true: Chrome then shows the PDF in the tab,
where it can be saved. A server that forces a download is caught by downloads.py."""
import json
from pathlib import Path
import urllib.request
from urllib.parse import quote, urlsplit

RULES = json.loads(Path(__file__).with_name("publishers.json").read_text(encoding="utf-8"))["rules"]

# ScienceDirect serves a "security verification" page to script-driven tabs. Never try to
# get past it: the agent uses the click flow in references/pdf-downloads.md instead.
SCRIPT_RESISTANT = ("10.1016/",)


def _rules(doi):
    return [rule for rule in RULES if any(doi.lower().startswith(p) for p in rule["doi_prefixes"])]


def candidates(doi="", url=""):
    """URLs to open, best first: the publisher's PDF endpoints for this DOI, then the
    article page through doi.org. Without a DOI, the item's URL."""
    found = []
    if doi:
        suffix = doi.split("/", 1)[1]
        values = {"doi": quote(doi, safe="/.:()-_;"), "suffix": quote(suffix, safe="/.:()-_;"),
                  "suffix_nodots": quote(suffix.replace(".", ""), safe="/:()-_;")}
        for rule in _rules(doi):
            found += [template.format(**values) for template in rule["pdf_urls"]]
        found.append("https://doi.org/" + values["doi"])
    elif url:
        found.append(url)
    return list(dict.fromkeys(found))


def group(doi="", url=""):
    """Papers of one publisher are fetched one at a time, even with several tabs."""
    if doi:
        rules = _rules(doi)
        return rules[0]["name"] if rules else doi.split("/", 1)[0]
    return (urlsplit(url).hostname or url).removeprefix("www.")


def resolve(doi, timeout=10):
    """The article page doi.org points to, as https (only doi.org is asked). Some DOIs point
    to http:// pages, which the proxy then serves as http and Chrome blocks. None if unknown."""
    api = "https://doi.org/api/handles/" + quote(doi, safe="/.:()-_;") + "?type=URL"
    try:
        request = urllib.request.Request(api, headers={"User-Agent": "zotero-pdf/1.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            values = json.loads(response.read(200_000)).get("values") or []
    except Exception:
        return None
    for value in values:
        url = (value.get("data") or {}).get("value")
        if value.get("type") == "URL" and isinstance(url, str) and url.startswith(("http://", "https://")):
            return "https://" + url.split("://", 1)[1]
    return None
