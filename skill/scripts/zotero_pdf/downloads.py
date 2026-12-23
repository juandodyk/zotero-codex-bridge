"""Chrome's own record of file downloads, read-only. Never browsing history or cookies.

Some publishers make Chrome download the PDF instead of showing it in the tab. The
saver then finds that download by the URL it requested, among downloads that
started after it opened the link."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from .model import PDFError

CHROME_EPOCH_OFFSET = 11644473600   # seconds from 1601-01-01 (Chrome's epoch) to 1970-01-01
# Chrome writes download rows to its History file in batches about every 10 s, so a download
# that has started (or even finished) can stay invisible here for that long.
START_GRACE = 25


def chrome_history():
    root = Path.home() / "Library/Application Support/Google/Chrome"
    try:
        profile = json.loads((root / "Local State").read_text())["profile"]["last_used"]
    except (OSError, ValueError, KeyError, TypeError):
        profile = "Default"
    if not isinstance(profile, str) or Path(profile).name != profile:
        raise PDFError("Invalid Chrome profile name in Local State")
    return root / profile / "History"


class ChromeDownloads:
    """Reads only the downloads tables of Chrome's History database, in place and read-only.

    Chrome sometimes holds an exclusive rollback-journal lock; only then an immutable
    connection reads the committed file. A WAL database is always read normally, since
    ignoring its WAL could miss the newest rows."""
    def __init__(self, path=None):
        self.path = Path(path or chrome_history()).expanduser()

    def query(self, sql, params=()):
        if not self.path.is_file():
            raise PDFError("Chrome's download record is unavailable")
        uri = self.path.as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as connection:
                return connection.execute(sql, params).fetchall()
        except sqlite3.OperationalError as error:
            if "locked" not in str(error).lower() or Path(str(self.path) + "-wal").exists():
                raise PDFError(f"Cannot read Chrome's download record: {error}") from error
            with closing(sqlite3.connect(uri + "&immutable=1", uri=True, timeout=0)) as connection:
                return connection.execute(sql, params).fetchall()

    def baseline(self):
        return self.query("SELECT COALESCE(MAX(id), 0) FROM downloads")[0][0]

    def _rows(self, needles, after=0, since=None):
        needles = [needles] if isinstance(needles, str) else list(needles)
        sql = """SELECT DISTINCT d.id, d.target_path, d.state, d.received_bytes, d.total_bytes
                 FROM downloads d JOIN downloads_url_chains u ON u.id = d.id
                 WHERE d.id > ? AND (""" + " OR ".join("instr(u.url, ?) > 0" for _ in needles) + ")"
        params = [after, *needles]
        if since is not None:
            sql += " AND d.start_time >= ?"
            params.append(int((since + CHROME_EPOCH_OFFSET) * 1_000_000))
        return self.query(sql + " ORDER BY d.id", params)

    def wait(self, urls, after, timeout, claim=lambda identity: True):
        """The completed download, started after row `after`, whose redirect chain contains
        one of these exact URLs. claim(id) must accept it (one tab per download).

        None if no such download shows up within START_GRACE seconds (the link showed a page
        instead); an error if two match, or Chrome canceled or interrupted it."""
        start, claimed = time.monotonic(), None
        while True:
            rows = self._rows(urls, after)
            if len(rows) > 1:
                raise PDFError("Chrome started several downloads for this link; not choosing one")
            if rows:
                identity, path, state, received, total = rows[0]
                if claimed != identity:
                    if not claim(identity):
                        raise PDFError("another tab already took this download")
                    claimed = identity
                if state == 2:
                    raise PDFError("Chrome's download was canceled")
                if state == 3:
                    raise PDFError("Chrome interrupted the download")
                source = Path(path or "")
                if (state == 1 and source.is_absolute() and source.is_file() and not source.is_symlink()
                        and received > 0 and (not total or received >= total)):
                    return source
            elif time.monotonic() - start > min(START_GRACE, timeout):
                return None
            if time.monotonic() - start > timeout:
                raise PDFError(f"Chrome's download did not finish in {timeout:g}s")
            time.sleep(0.4)

    def recent(self, needle, hours=2):
        """The one completed download in the last `hours` whose URL contains needle."""
        rows = [r for r in self._rows(needle, since=time.time() - hours * 3600) if r[2] == 1]
        if not rows:
            raise PDFError(f"No completed Chrome download in the last {hours} h has '{needle}' in its URL; "
                           "ask the user to press download in the PDF tab")
        if len(rows) > 1:
            raise PDFError(f"{len(rows)} recent Chrome downloads match '{needle}'; give a more specific text or --file")
        path = Path(rows[0][1] or "")
        if not path.is_absolute() or not path.is_file():
            raise PDFError(f"The matching download is no longer at {path}")
        return path
