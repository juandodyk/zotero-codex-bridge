"""Does a PDF belong to this Zotero item? Checked on the first three pages' text."""
import re
import subprocess


def words(text):
    return set(re.findall(r"[a-z]{5,}", text.lower()))


def check(item, path):
    """(ok, note). Passes on the item's DOI; else on at least half of the title's words
    (5+ letters, and at least two when the title has two); else, for old scans with a
    garbled text layer, on every author's last name plus the year or first page. A PDF
    with no text layer can't be checked: it passes with a note the user should see. A PDF
    whose text can't be extracted at all fails."""
    try:
        result = subprocess.run(["pdftotext", "-l", "3", str(path), "-"],
                                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"could not read the PDF's text ({type(error).__name__})"
    if result.returncode:
        return False, "could not read the PDF's text (" + (result.stderr.strip().splitlines() or ["pdftotext failed"])[-1][:120] + ")"
    text = result.stdout
    doi = (item.get("DOI") or "").strip().lower()
    # The DOI, possibly broken across lines, and not the start of a longer DOI.
    if doi and re.search(r"\s*".join(map(re.escape, doi)) + r"(?![a-z0-9_/-])(?!\.[a-z0-9])", text.lower()):
        return True, "DOI found"
    if len(text.strip()) < 200:
        return True, "no text layer (scan); not checked"
    want = words(item.get("title", ""))
    hits = want & words(text)
    share = len(hits) / max(1, len(want))
    if want and share >= 0.5 and len(hits) >= min(2, len(want)):
        return True, f"title words found: {share:.2f}"
    low = text.lower()
    names = [c.get("lastName", "") for c in item.get("creators", [])
             if c.get("creatorType", "author") == "author" and c.get("lastName")]
    year = (re.search(r"\d{4}", item.get("date", "")) or [None])[0]
    first_page = (item.get("pages") or "").split("-")[0].strip()
    if names and all(n.lower() in low for n in names) and (
            (year and year in text) or (first_page and re.search(rf"\b{re.escape(first_page)}\b", text))):
        return True, f"title words found: {share:.2f}; matched on authors and year/page (garbled text layer?)"
    return False, f"title words found: {share:.2f}; authors with year or page not found either"
