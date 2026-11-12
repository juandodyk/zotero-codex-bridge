"""Resumable download/import orchestration; browser backends are injected."""
from dataclasses import dataclass
import hashlib
import json
import os

from .model import PDFError, UncertainImport, normalize_doi, public_url
from .proxy import DownloadCanceled, LoginRequired, unproxify
from .state import pdf_digest


class Bridge:
    def __init__(self):
        from zotero_bridge import call, BridgeError
        self._call, self._error = call, BridgeError

    def call(self, action, input_data, **kwargs):
        try:
            return self._call(action, input_data, **kwargs)
        except self._error as error:
            raise PDFError(str(error)) from error

    def get(self, ref):
        return self.call("item.get", {"item": ref, "children": True})

    def attach(self, ref, path):
        return self.call("item.attach", {"item": ref, "attachments": [
            {"path": str(path), "title": "Publisher PDF", "contentType": "application/pdf"}
        ]}, timeout=600)

    def provenance(self, ref, source):
        item = self.get(ref)
        if item.get("url") != source:
            self.call("item.update", {"item": ref, "patch": {"fields": {"url": source}}})

    def trash(self, ref):
        return self.call("items.trash", {"items": [ref]})


def child_ref(job, key):
    return {**job.ref, "key": key}


def pdf_children(parent):
    return [c for c in parent.get("children", []) if not c.get("deleted")
            and c.get("itemType") == "attachment" and c.get("contentType") == "application/pdf"]


def validate_parent(job, parent):
    if (parent.get("key") != job.zotero_key or parent.get("deleted")
            or parent.get("itemType") in {"attachment", "note", "annotation"}
            or not parent.get("itemType") or parent.get("parentItem")):
        raise PDFError(f"{job.id}: target must be an existing, untrashed regular Zotero item")
    if job.doi and parent.get("DOI"):
        if normalize_doi(parent["DOI"]).lower() != job.doi.lower():
            raise PDFError(f"{job.id}: manifest DOI does not match the Zotero parent")


def validate_old(job, record):
    if record.get("itemType") != "attachment" or record.get("parentItem") != job.zotero_key:
        raise PDFError(f"{job.id}: replacement {record.get('key')} is not an attachment of this parent")
    if record.get("contentType") != "application/pdf":
        raise PDFError(f"{job.id}: replacement must be a PDF attachment")


@dataclass
class Options:
    attach: bool = False
    replace: bool = False
    add: bool = False
    retry_uncertain: bool = False
    max_bytes: int = 100 * 1024 * 1024


class Runner:
    def __init__(self, journal, browser, rules, bridge=None, options=None, log=print):
        self.journal, self.browser, self.rules, self.bridge = journal, browser, rules, bridge
        self.options, self.log = options or Options(), log

    def preflight(self, jobs):
        # Validate the whole batch before opening Chrome or making library writes.
        if not self.options.attach:
            return
        for job in jobs:
            validate_parent(job, self.bridge.get(job.ref))
            if self.options.replace:
                for key in job.replace_attachments:
                    validate_old(job, self.bridge.get(child_ref(job, key)))

    def _reconcile(self, job, entry, parent, *, allow_retry=False):
        intent = entry.get("intent")
        if not isinstance(intent, dict):
            raise UncertainImport("Interrupted import has no valid intent record; inspect Zotero and report.json")
        created = [c for c in pdf_children(parent) if c["key"] not in intent["before_keys"]
                   and c.get("filename") == intent["filename"]]
        if len(created) == 1:
            entry.update(attachment_key=created[0]["key"], phase="attached")
            self.journal.save()
            return created[0]
        entry["phase"] = "uncertain"
        self.journal.save()
        if not created and allow_retry:
            entry.pop("intent", None)
            entry["phase"] = "downloaded"
            self.journal.save()
            return None
        raise UncertainImport("Import outcome is uncertain; check Zotero before retrying. "
                              "After confirming no import is pending, use --retry-uncertain --only " + job.id)

    def _download(self, job, entry):
        target = self.journal.directory / job.filename
        urls = self.rules.urls(job)
        resolver = hashlib.sha256(json.dumps(urls).encode()).hexdigest()
        if (entry.get("sha256") and entry.get("path") == str(target)
                and entry.get("resolver") == resolver):
            try:
                if pdf_digest(target, self.options.max_bytes) == entry["sha256"]:
                    return target
            except PDFError:
                pass
        if not urls:
            urls = self.browser.discover(job)
        if not urls:
            raise PDFError("No publisher PDF link found. Supply an explicit pdf_urls entry")
        errors = []
        partial = target.with_suffix(".pdf.part")
        for index, url in enumerate(urls, 1):
            try:
                self.log(f"{job.id}: downloading ({index}/{len(urls)})")
                self.browser.download(url, partial, job)
                digest = pdf_digest(partial, self.options.max_bytes)
                os.replace(partial, target)
                entry.update(path=str(target), sha256=digest, source=public_url(unproxify(url)),
                             resolver=resolver, phase="downloaded")
                self.journal.save()
                return target
            except (LoginRequired, DownloadCanceled):
                raise  # Keep this login session; do not open more candidates/tabs.
            except Exception as error:
                # Do not put redirect/session URLs into logs or the journal.
                errors.append(f"candidate {index}: {type(error).__name__}")
                self.log(f"{job.id}: candidate {index} failed")
                entry["download_error"] = str(error).split("\n", 1)[0] if isinstance(error, PDFError) else type(error).__name__
            finally:
                partial.unlink(missing_ok=True)
        detail = entry.get("download_error", "publisher download failed")
        raise PDFError(f"{detail} ({'; '.join(errors)})")

    def run_job(self, job):
        entry = self.journal.entry(job)
        parent, attached = None, None
        if self.options.attach:
            parent = self.bridge.get(job.ref)
            validate_parent(job, parent)
            children = pdf_children(parent)
            if entry.get("phase") in {"attaching", "uncertain"}:
                attached = self._reconcile(job, entry, parent, allow_retry=self.options.retry_uncertain)
            elif entry.get("attachment_key"):
                attached = next((c for c in children if c["key"] == entry["attachment_key"]), None)
                if attached is None:
                    raise PDFError("Previously attached PDF is missing/trashed; inspect Zotero before resetting its journal entry")
            # Also avoid duplicates if the local cache/journal has been removed.
            sources = {public_url(unproxify(u)) for u in self.rules.urls(job)}
            if not attached:
                attached = next((c for c in children if c["key"] not in job.replace_attachments
                                 and c.get("url") and public_url(unproxify(c["url"])) in sources), None)
                if attached:
                    entry.update(attachment_key=attached["key"], source=public_url(attached["url"]), phase="attached")
                    self.journal.save()
            if not attached and children and not (self.options.add or self.options.replace):
                return "skipped-existing-pdf"
            if not attached and self.options.replace:
                if children and not job.replace_attachments:
                    raise PDFError("Existing PDFs require explicit replace_attachments or --add")
                active_old = []
                for key in job.replace_attachments:
                    old = self.bridge.get(child_ref(job, key))
                    validate_old(job, old)
                    if not old.get("deleted"):
                        active_old.append(key)
                if children and not active_old:
                    raise PDFError("Listed replacement PDFs are already trashed, but another PDF exists. "
                                   "Inspect Zotero instead of creating a possible duplicate")
        if not attached:
            target = self._download(job, entry)
            if not self.options.attach:
                return "downloaded"
            # Refetch after download: the user may have changed the item meanwhile.
            parent = self.bridge.get(job.ref)
            validate_parent(job, parent)
            if pdf_children(parent) and not (self.options.add or self.options.replace):
                return "skipped-existing-pdf"
            entry.update(phase="attaching", intent={"filename": target.name,
                         "before_keys": [c["key"] for c in parent.get("children", [])]})
            self.journal.save()  # Must reach disk before sending a write to Zotero.
            try:
                result = self.bridge.attach(job.ref, target)
                entry.update(attachment_key=result["attachments"][0]["key"], phase="attached")
                self.journal.save()
            except Exception:
                entry["phase"] = "uncertain"
                self.journal.save()
                try:
                    self._reconcile(job, entry, self.bridge.get(job.ref))
                except UncertainImport:
                    raise
                except Exception as error:
                    raise UncertainImport("Cannot reconcile import; do not submit again until Zotero is available") from error
            parent = self.bridge.get(job.ref)
            attached = next((c for c in pdf_children(parent) if c["key"] == entry["attachment_key"]), None)
            if not attached:
                raise UncertainImport("Imported attachment could not be confirmed under the target parent")
        if entry.get("source"):
            self.bridge.provenance(child_ref(job, attached["key"]), entry["source"])
        if self.options.replace:
            # Confirm replacement in the parent before every cleanup pass.
            fresh = self.bridge.get(job.ref)
            if attached["key"] not in {c["key"] for c in pdf_children(fresh)}:
                raise PDFError("Replacement is no longer present; old attachments were retained")
            for key in job.replace_attachments:
                if key == attached["key"]:
                    continue
                old = self.bridge.get(child_ref(job, key))
                validate_old(job, old)
                if not old.get("deleted"):
                    entry["phase"] = "cleanup"
                    self.journal.save()
                    self.bridge.trash(child_ref(job, key))
                    if not self.bridge.get(child_ref(job, key)).get("deleted"):
                        raise PDFError("Old attachment was not confirmed in Trash; rerun to finish cleanup")
        entry.update(phase="complete")
        entry.pop("intent", None)
        entry.pop("error", None)
        entry.pop("download_error", None)
        self.journal.save()
        return "attached"
