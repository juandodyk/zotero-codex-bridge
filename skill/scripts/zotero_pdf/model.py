"""Manifest validation and identities. No browser or Zotero side effects."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class PDFError(RuntimeError):
    """An actionable error suitable for compact command-line output."""


class UncertainImport(PDFError):
    """Zotero might still be importing; never automatically submit again."""


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PDFError(f"Cannot read JSON at {path}: {error}") from error


def checked_url(value):
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise PDFError("URLs must be strings without control characters")
    try:
        parts = urlsplit(value)
        valid = parts.scheme in {"https", "http"} and parts.hostname and not (
            parts.username or parts.password)
        _ = parts.port
    except ValueError:
        valid = False
    if not valid:
        raise PDFError("Expected an HTTP(S) URL without embedded credentials")
    return value


def public_url(value):
    """Do not persist signed/session query parameters in logs or Zotero fields."""
    parts = urlsplit(value)
    # Keep article identifiers; ignore session tokens and download/view switches.
    safe_query = [(k, v) for k, v in parse_qsl(parts.query)
                  if k.lower() in {"id", "doi", "article", "pii", "type"}]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(sorted(safe_query)), ""))


def normalize_doi(value):
    if not isinstance(value, str):
        raise PDFError("doi must be a string")
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I)
    if not re.fullmatch(r"10\.\d{4,9}/\S+", value) or any(ord(c) < 32 for c in value):
        raise PDFError("Invalid DOI")
    return value


def checked_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{8}", value):
        raise PDFError("Zotero keys must contain eight uppercase letters/digits")
    return value


@dataclass(frozen=True)
class Job:
    id: str
    zotero_key: str
    doi: str = ""
    pdf_urls: tuple[str, ...] = ()
    landing_url: str = ""
    library_id: int | None = None
    replace_attachments: tuple[str, ...] = ()
    expected_filename: str = ""

    @property
    def ref(self):
        return {"key": self.zotero_key, **(
            {"libraryID": self.library_id} if self.library_id is not None else {})}

    @property
    def fingerprint(self):
        # Replacement cleanup can change without invalidating the downloaded PDF.
        identity = asdict(self)
        identity.pop("replace_attachments")
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    @property
    def filename(self):
        return f"{self.id}-{self.fingerprint[:12]}.pdf"


def load_manifest(path):
    return parse_jobs(read_json(path))


def manifest_arg(value):
    """Inline JSON (like the bridge's --data), @path, or a plain path."""
    text = value.strip()
    if text[:1] in "{[":
        try:
            return parse_jobs(json.loads(text))
        except ValueError as error:
            raise PDFError(f"Invalid manifest JSON: {error}") from error
    return load_manifest(Path(text[1:] if text.startswith("@") else text).expanduser())


def parse_jobs(data):
    if isinstance(data, dict) and "jobs" not in data and "zotero_key" in data:
        data = [data]  # A single job object.
    if isinstance(data, dict):
        if set(data) - {"version", "jobs"} or data.get("version", 1) != 1:
            raise PDFError("Manifest takes only jobs (and optional version: 1)")
        data = data.get("jobs")
    if not isinstance(data, list) or not data:
        raise PDFError("Manifest must contain a non-empty jobs array (or legacy list)")
    allowed = set(Job.__dataclass_fields__) | {"citekey"}
    jobs, ids, parents = [], set(), set()
    for index, entry in enumerate(data):
        try:
            if not isinstance(entry, dict) or set(entry) - allowed:
                raise PDFError("Each job must be an object with only documented fields")
            values = dict(entry)
            if "id" in values and "citekey" in values:
                raise PDFError("Use id or the legacy citekey alias, not both")
            identity = values.pop("id", values.pop("citekey", None)) or values.get("zotero_key")
            if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", identity):
                raise PDFError("id must be 1–80 filename-safe characters, beginning with a letter/digit")
            values["id"] = identity
            values["zotero_key"] = checked_key(values.get("zotero_key"))
            if "doi" in values:
                values["doi"] = normalize_doi(values["doi"])
            for name in ("pdf_urls", "replace_attachments"):
                items = values.get(name, [])
                if not isinstance(items, list):
                    raise PDFError(f"{name} must be an array")
                check = checked_url if name == "pdf_urls" else checked_key
                values[name] = tuple(dict.fromkeys(check(v) for v in items))
            if values.get("landing_url"):
                checked_url(values["landing_url"])
            elif "landing_url" in values and values["landing_url"] != "":
                raise PDFError("landing_url must be a URL or empty string")
            lib = values.get("library_id")
            if lib is not None and (type(lib) is not int or lib < 1):
                raise PDFError("library_id must be a positive integer")
            pattern = values.get("expected_filename", "")
            if not isinstance(pattern, str) or any(c in pattern for c in ("/", "\\", "\0")):
                raise PDFError("expected_filename must be a basename/glob, not a path")
            if not any(values.get(n) for n in ("doi", "pdf_urls", "landing_url")):
                raise PDFError("Supply doi, pdf_urls, or landing_url")
            if values["zotero_key"] in values["replace_attachments"]:
                raise PDFError("The parent cannot be a replacement attachment")
            parent = (lib, values["zotero_key"])
            if identity in ids or parent in parents:
                raise PDFError("Duplicate job id or parent; combine alternative URLs in one job")
            ids.add(identity)
            parents.add(parent)
            jobs.append(Job(**values))
        except (PDFError, TypeError) as error:
            raise PDFError(f"Manifest job {index + 1}: {error}") from error
    return jobs


def positive_number(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("must be a finite positive number")
    return number
