"""Atomic checkpoints, process locks, and inexpensive PDF/cache checks."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .model import PDFError, read_json


def atomic_json(path, value):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def process_lock(path):
    """Kernel-owned lock; automatically released after crashes, never stale."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                stream.write(b"0")
                stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise PDFError(f"Another downloader is using {path}; wait for it to finish") from error
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def pdf_digest(path, max_bytes=100 * 1024 * 1024):
    """Check file completion/type only. No publication/version/content matching."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise PDFError(f"PDF is missing or is a symlink: {path.name}")
    size = path.stat().st_size
    if size < 16 or size > max_bytes:
        raise PDFError(f"PDF size must be 16 bytes–{max_bytes} bytes: {path.name}")
    with path.open("rb") as stream:
        if not stream.read(5) == b"%PDF-":
            raise PDFError(f"Not a PDF (possibly a login/challenge page): {path.name}")
        stream.seek(max(0, size - 4096))
        if b"%%EOF" not in stream.read():
            raise PDFError(f"PDF download appears incomplete: {path.name}")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return digest


class Journal:
    def __init__(self, directory):
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / "report.json"
        self.data = read_json(self.path) if self.path.exists() else {"version": 1, "jobs": {}}
        if (not isinstance(self.data, dict) or self.data.get("version") != 1
                or not isinstance(self.data.get("jobs"), dict)):
            raise PDFError("Unsupported report format; use a separate --output directory")

    def save(self):
        atomic_json(self.path, self.data)

    def entry(self, job):
        entry = self.data["jobs"].get(job.id, {})
        if not isinstance(entry, dict):
            raise PDFError(f"Invalid report entry: {job.id}")
        if entry and entry.get("fingerprint") != job.fingerprint:
            if entry.get("phase") in {"attaching", "uncertain"}:
                raise PDFError(f"{job.id}: resolve its interrupted import before changing the manifest")
            entry = {}
        if not entry:
            entry = {"fingerprint": job.fingerprint, "ref": job.ref, "phase": "pending"}
            self.data["jobs"][job.id] = entry
        return entry
