"""Chrome tabs for the PDF saver. No cookies or credentials are read.

The saver's own tabs are opened, navigated and read through the browse extension
(~/.local/bin/browse): it works in background tabs and waits for page loads, so
Chrome never comes to the front. AppleScript saves a tab's document to disk (the
raw PDF when Chrome shows one), brings a sign-in tab forward on purpose, and finds
tabs the user opened. Browse tab ids are Chrome's own tab ids, so both address the
same tab.
"""
import json
from pathlib import Path
import subprocess
import time

from .model import PDFError

BROWSE = Path.home() / ".local" / "bin" / "browse"
GROUP = "zotero-pdf"


class BrowseError(PDFError):
    pass


def browse(*args, timeout=60):
    if not BROWSE.exists():
        raise BrowseError("browse is not installed (~/.local/bin/browse); run `browse install`")
    try:
        result = subprocess.run([str(BROWSE), *map(str, args)], text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise BrowseError(f"browse {args[0]} did not answer in {timeout:g}s") from error
    except OSError as error:
        raise BrowseError(f"browse failed: {error}") from error
    if result.returncode:
        raise BrowseError((result.stderr or result.stdout).strip()[:400] or f"browse {args[0]} failed")
    return result.stdout.strip()


# What the saver needs from a page, read in browse's isolated world (the page can't see it).
# Links are the publisher's own PDF links, best first:
#  1. citation_pdf_url (and wkhealth_pdf_url) metadata;
#  2. Ingenta (Annual Reviews and others): a download form whose action is the PDF;
#  3. Wiley: the epdf viewer page wraps /doi/pdfdirect/<doi>;
#  4. Atypon without metadata (University of Chicago Press): /doi/pdf/<doi> links, first
#     without ?download=true (Chrome then shows the PDF), then as given (some journals
#     only serve the file as a download).
#  5. AMS (pubs.ams.org), whose article page has no PDF metadata and also links other
#     articles' PDFs: the .pdf link whose file name is the page's article id (the last
#     path segment, S0894-0347-2021-00996-7 -> .../S0894-0347-2021-00996-7.pdf).
# 3 and 4 must name this item's DOI, and 5 the page's id, so related-article links are never followed.
PROBE = r"""(_, doi) => {
  const out = {ct: document.contentType, url: location.href, title: document.title,
               ready: document.readyState, links: []};
  if (out.ct === 'application/pdf') return out;
  // For sign-on pages: a visible text field; any visible control outside the footer (whose
  // links are on Microsoft's pages even when they ask nothing); a document sent with no
  // content (measured by size, because extensions add elements to the page).
  const visible = e => { const r = e.getBoundingClientRect();
    return r.width > 1 && r.height > 1 && e.checkVisibility({visibilityProperty: true}) };
  const some = css => [...document.querySelectorAll(css)].some(e =>
    !e.closest('footer, #footer, [role="contentinfo"]') && visible(e));
  out.field = some('input:not([type]), input[type="text"], input[type="email"], input[type="password"], input[type="tel"], input[type="number"]');
  out.control = some('input:not([type="hidden"]), button, select, a[href], [role="button"], iframe');
  out.blank = performance.getEntriesByType('navigation')[0]?.decodedBodySize === 0
    && !document.scripts.length && !document.forms.length;
  const d = (doi || '').toLowerCase();
  // This DOI and not a longer one (10.1/abc1 is not 10.1/abc10); ".pdf" may follow it.
  const exact = new RegExp(d.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '(?![a-z0-9_/-])(?!\\.(?!pdf(?![a-z0-9]))[a-z0-9])');
  const ours = u => { try { return !d || exact.test(decodeURIComponent(u).toLowerCase()) } catch { return false } };
  const add = u => {
    if (!u) return;
    try { u = new URL(u, location.href).href } catch { return }
    if (u.startsWith('https://') && !out.links.includes(u)) out.links.push(u);
  };
  for (const name of ['citation_pdf_url', 'wkhealth_pdf_url'])
    add(document.querySelector(`meta[name="${name}"]`)?.content);
  for (const form of document.querySelectorAll('form[action*="mimeType=pdf"]')) add(form.getAttribute('action'));
  for (const m of document.documentElement.outerHTML.matchAll(/["'](\/doi\/pdfdirect\/10\.[^"'?#\s]+)/g))
    if (ours(m[1])) add(m[1]);
  for (const a of document.querySelectorAll('a[href*="/doi/pdf/10."]')) {
    const href = a.getAttribute('href').split('#')[0];
    if (ours(href)) { add(href.split('?')[0]); add(href); }
  }
  const id = location.pathname.split('/').filter(Boolean).pop() || '';
  if (id.length >= 6 && /\d/.test(id))
    for (const a of document.querySelectorAll('a[href$=".pdf"]'))
      if (a.getAttribute('href').split(/[?#]/)[0].split('/').pop() === id + '.pdf') add(a.getAttribute('href'));
  const text = document.body?.innerText || '';
  out.text = text.slice(0, 1500);
  // The publisher offers to sell the article: no subscription access through this route.
  out.paywall = /get (full )?access to this article|purchase (this )?(article|pdf)|buy (this )?article|rent this article|purchase options/i.test(text);
  return out;
}"""


# URLs and IDs are passed as argv, never interpolated into AppleScript source.
SCRIPT = '''on run argv
  set operation to item 1 of argv
  tell application "Google Chrome"
    if operation is "urls" or operation is "find" then
      -- Only tabs whose URL starts with the prefix; other tabs' URLs never leave Chrome.
      set found to {}
      repeat with w in windows
        repeat with t in tabs of w
          if (URL of t) starts with (item 2 of argv) then
            if operation is "urls" then
              set end of found to (URL of t)
            else
              set end of found to (id of t as text)
            end if
          end if
        end repeat
      end repeat
      set AppleScript's text item delimiters to linefeed
      return found as text
    end if
    set targetID to item 2 of argv
    repeat with w in windows
      repeat with n from 1 to count of tabs of w
        set t to tab n of w
        if (id of t as text) is targetID then
          if operation is "status" then
            return (URL of t) & linefeed & (loading of t as text)
          else if operation is "foreground" then
            set active tab index of w to n
            set index of w to 1
            activate
          else if operation is "close" then
            close t
          else if operation is "save" then
            -- In Chrome's PDF viewer this writes the raw PDF bytes (Chrome may
            -- append its own extension to the requested path).
            save t in POSIX file (item 3 of argv) as "only html"
          end if
          return "ok"
        end if
      end repeat
    end repeat
    error "The tab is closed" number -5000
  end tell
end run
'''


def _applescript(operation, *args):
    try:
        result = subprocess.run(["osascript", "-", operation, *map(str, args)], input=SCRIPT,
                                text=True, capture_output=True, timeout=15, check=True)
        return result.stdout.strip()
    except subprocess.CalledProcessError as error:
        if "closed" in (error.stderr or ""):
            raise PDFError("The tab was closed") from error
        raise PDFError("Chrome did not answer through Apple Events") from error
    except (subprocess.SubprocessError, OSError) as error:
        raise PDFError("Chrome did not answer through Apple Events") from error


class ChromeTab:
    def __init__(self, identity):
        self.id = str(identity)

    @classmethod
    def open(cls):
        """A new background tab owned by the saver (kept open until closed: a sign-in can take minutes)."""
        out = browse("tabs", "new", "--json", json.dumps({"url": "about:blank", "keepOpen": True, "group": GROUP}))
        try:
            return cls(json.loads(out)["tab"])
        except (ValueError, KeyError) as error:
            raise BrowseError("browse did not return a tab; check `browse status`") from error

    def goto(self, url, timeout):
        """Navigate and wait for the page's load event. Returns browse's result: url, title,
        status, and challenge when browse saw a bot check. A navigation that turns into a
        download ends as ERR_ABORTED: {"aborted": True}."""
        try:
            out = browse("navigate", url, "--tab", self.id, "--waitUntil", "load",
                         "--timeout", int(timeout * 1000), timeout=timeout + 20)
        except BrowseError as error:
            if "ERR_ABORTED" in str(error):
                return {"aborted": True}
            raise
        try:
            return json.loads(out)
        except ValueError:
            return {}

    def probe(self, doi=""):
        """The page's content type, URL, title, start of its text, and its own PDF links."""
        out = browse("eval", self.id, PROBE, "--arg", json.dumps(doi), "--timeout", 15000, timeout=30)
        try:
            return json.loads(out)
        except ValueError as error:
            raise BrowseError("Could not read the page") from error

    def url(self):
        try:
            return json.loads(browse("eval", self.id, "location.href", "--timeout", 5000, timeout=15))
        except (BrowseError, ValueError):
            return ""   # mid-navigation; ask again

    def status(self):
        url, _, loading = _applescript("status", self.id).rpartition("\n")
        return url, loading == "true"

    def save_pdf(self, path):
        """Save the tab's document; returns the file if it is a PDF, else None."""
        path = Path(path)
        for old in path.parent.glob(path.name + "*"):
            old.unlink(missing_ok=True)
        _applescript("save", self.id, path)
        saved = []
        for _ in range(300):   # Chrome writes asynchronously; never take an unfinished file
            saved = [p for p in path.parent.glob(path.name + "*") if p.is_file()]
            if saved and not any(p.name.endswith(".crdownload") for p in saved):
                break
            time.sleep(0.1)
        else:
            for candidate in saved:
                candidate.unlink(missing_ok=True)
            return None
        found = None
        for candidate in saved:
            with open(candidate, "rb") as handle:
                if found is None and handle.read(5) == b"%PDF-":
                    found = candidate
                    continue
            candidate.unlink(missing_ok=True)
        return found

    def foreground(self):
        _applescript("foreground", self.id)

    def close(self):
        try:
            browse("tabs", "close", "--tab", self.id, timeout=15)
        except BrowseError:
            _applescript("close", self.id)

    @classmethod
    def find(cls, prefix):
        """Tabs whose URL starts with prefix (IDs only)."""
        return [cls(i) for i in _applescript("find", prefix).splitlines() if i.strip().isdigit()]

    @staticmethod
    def urls(prefix):
        """URLs of tabs whose URL starts with prefix (nothing else leaves Chrome)."""
        return [u for u in _applescript("urls", prefix).splitlines() if u.strip()]
