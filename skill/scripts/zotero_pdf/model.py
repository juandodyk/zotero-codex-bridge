"""Errors and input checks shared by the PDF saver. No browser or Zotero side effects."""
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


class PDFError(RuntimeError):
    """An actionable error suitable for one line of output."""


class UncertainImport(PDFError):
    """Zotero might still be importing; never submit the same file again automatically."""


class StopBatch(PDFError):
    """Only a person can go on (sign-in, verification page): stop opening papers."""


class LoginRequired(StopBatch):
    """WashU sign-in is pending in a tab that was left open."""


class SignOnStalled(PDFError):
    """Single sign-on stopped at a page that asks the user for nothing. Only this paper fails."""


class Verification(StopBatch):
    """The site showed a bot check or CAPTCHA; never try to get past it."""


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
        valid = parts.scheme in {"https", "http"} and parts.hostname and not (parts.username or parts.password)
        _ = parts.port
    except ValueError:
        valid = False
    if not valid:
        raise PDFError("Expected an HTTP(S) URL without embedded credentials")
    return value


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
