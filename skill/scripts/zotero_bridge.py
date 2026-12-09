#!/usr/bin/env python3
"""CLI for the authenticated Zotero Codex Bridge."""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


DEFAULT_URL = "http://127.0.0.1:23119/codex/v1"
DEFAULT_TOKEN_FILE = Path.home() / ".codex" / "zotero-bridge-token"
DEFAULT_TIMEOUT = 30
# Attachment imports can take minutes, and Zotero keeps going after a client timeout.
IMPORT_TIMEOUT = 600
BOOKMARK_TIMEOUT = 1800
SEARCH_MODES = ["titleCreatorYear", "fields", "everything"]
DOI_PATTERN = re.compile(r"^(https?://(dx\.)?doi\.org/|doi:\s*)?10\.\d{4,}/\S+$", re.IGNORECASE)
ISBN_PATTERN = re.compile(r"^(97[89])?[\d -]{9,}[\dXx]$")


class BridgeError(RuntimeError):
    pass


def read_json(value: str, label: str) -> Any:
    if value.startswith("@"):
        path = Path(value[1:]).expanduser()
        try:
            value = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise BridgeError(f"Cannot read {label} JSON from {path}: {exc}") from exc
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise BridgeError(f"Invalid JSON for {label}: {exc}") from exc


def token() -> str:
    env_token = os.environ.get("ZOTERO_CODEX_BRIDGE_TOKEN")
    if env_token:
        return env_token.strip()
    token_file = Path(os.environ.get("ZOTERO_CODEX_BRIDGE_TOKEN_FILE", DEFAULT_TOKEN_FILE))
    try:
        return token_file.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise BridgeError(f"Cannot read bridge token at {token_file}: {exc}") from exc


def call(action: str, input_data: dict[str, Any] | None = None, timeout: float = DEFAULT_TIMEOUT) -> Any:
    url = os.environ.get("ZOTERO_CODEX_BRIDGE_URL", DEFAULT_URL)
    body = json.dumps({"action": action, "input": input_data or {}}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Codex-Zotero-Token": token(),
            "User-Agent": "Zotero-Codex-Bridge-CLI/0.3",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(text)
            message = payload.get("error", {}).get("message", text)
        except json.JSONDecodeError:
            message = text or str(exc)
        raise BridgeError(f"Bridge request failed ({exc.code}): {message}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, TimeoutError):
            raise BridgeError(
                f"Bridge request '{action}' timed out after {timeout:g}s. Zotero may still be "
                "completing it; check the library (for example, search by DOI or title) "
                "before retrying."
            ) from exc
        if isinstance(reason, PermissionError) or getattr(reason, "errno", None) in (errno.EPERM, errno.EACCES):
            raise BridgeError(
                "Local network access to the bridge was denied by the environment "
                f"(likely an agent sandbox), not by Zotero: {reason}. Zotero's state is unknown."
            ) from exc
        raise BridgeError(
            "Zotero Codex Bridge is unavailable. Ensure Zotero Desktop is running "
            f"and the extension is enabled: {exc}"
        ) from exc

    if not payload.get("ok"):
        raise BridgeError(payload.get("error", {}).get("message", "Unknown bridge error"))
    return payload.get("result")


def self_update(path: str, allow_same_version: bool, wait: float = 60) -> dict[str, Any]:
    xpi = Path(path).expanduser().resolve()
    scheduled = call("bridge.update", {"path": str(xpi), "allowSameVersion": allow_same_version})
    # The plugin answers before swapping itself out (after a short delay), so
    # give the swap time to start, then wait for the new copy to answer.
    deadline = time.monotonic() + wait
    time.sleep(2)
    while time.monotonic() < deadline:
        try:
            status = call("status", timeout=5)
        except BridgeError:
            status = None
        if status and status.get("bridgeVersion") == scheduled["toVersion"]:
            return {**scheduled, "scheduled": False, "installed": True, "status": status}
        time.sleep(1)
    raise BridgeError(
        f"Zotero did not report bridge {scheduled['toVersion']} within {wait:g}s; "
        "check Tools → Plugins in Zotero"
    )


def item_ref(args: argparse.Namespace) -> dict[str, Any] | None:
    if getattr(args, "key", None):
        ref: dict[str, Any] = {"key": args.key}
        if getattr(args, "library_id", None) is not None:
            ref["libraryID"] = args.library_id
        return ref
    if getattr(args, "id", None) is not None:
        return {"id": args.id}
    return None


def item_refs(args: argparse.Namespace) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for key in args.key:
        ref: dict[str, Any] = {"key": key}
        if args.library_id is not None:
            ref["libraryID"] = args.library_id
        refs.append(ref)
    return refs + [{"id": item_id} for item_id in args.id]


def find_input(args: argparse.Namespace) -> dict[str, Any]:
    lookup: dict[str, Any] = {"doi": args.doi, "isbn": args.isbn, "title": args.title}
    if args.query:
        query = args.query.strip()
        if DOI_PATTERN.match(query):
            lookup["doi"] = lookup["doi"] or query
        elif ISBN_PATTERN.match(query) and len(re.sub(r"[^\dXx]", "", query)) in (10, 13):
            lookup["isbn"] = lookup["isbn"] or query
        else:
            lookup["title"] = lookup["title"] or query
    lookup = {name: value for name, value in lookup.items() if value}
    if not lookup:
        raise BridgeError("find requires a DOI, ISBN, or title")
    return {**lookup, "libraryID": args.library_id, "full": args.full}


STORAGE = Path(os.environ.get("ZOTERO_STORAGE", "~/Zotero/storage")).expanduser()
LIST_COMMANDS = {"selected", "find", "search", "recent", "duplicates"}
NOISE_FIELDS = {"abstractNote", "rights", "accessDate", "libraryCatalog", "dateAdded", "dateModified",
                "extra", "relations", "journalAbbreviation", "ISSN", "language", "shortTitle"}


def summary_line(item: dict[str, Any]) -> str:
    """One line per item: KEY type | creators | date | title | DOI | aN nN | match."""
    counts = "".join(f"{p}{item[k]}" for k, p in (("attachments", "a"), ("notes", "n")) if item.get(k))
    kind = item.get("itemType", "")
    head = item.get("key", "?") + ("" if kind in ("", "journalArticle") else f" ({kind})")
    parts = [head, item.get("creators") or "",
             str(item.get("date") or "")[:10], item.get("title") or "", item.get("DOI") or "", counts,
             ",".join(item.get("match") or [])]
    while parts and not parts[-1]:
        parts.pop()
    return " | ".join(parts)


def compact_creators(creators: Any) -> Any:
    if not isinstance(creators, list):
        return creators
    names = []
    for c in creators:
        name = c.get("lastName") or c.get("name") or ""
        if c.get("firstName"):
            name += ", " + c["firstName"]
        if c.get("creatorType") not in (None, "author"):
            name += f" [{c['creatorType']}]"
        names.append(name)
    return "; ".join(names)


def compact_child(child: Any) -> Any:
    if not isinstance(child, dict):
        return child
    keep = {k: v for k, v in child.items() if k in ("key", "itemType", "contentType", "filename", "note")}
    if keep.get("filename") and child.get("key"):
        path = STORAGE / child["key"] / keep.pop("filename")
        keep["path"] = str(path)
    if keep.get("itemType") != "note" and "path" not in keep and child.get("title"):
        keep["title"] = child["title"]
    if isinstance(keep.get("note"), str) and len(keep["note"]) > 200:
        keep["note"] = keep["note"][:200] + "…"
    return keep


def compact_record(record: Any) -> Any:
    """Drop fields that rarely matter (abstract, rights, timestamps) and empty values."""
    if not isinstance(record, dict):
        return record
    out = {}
    for k, v in record.items():
        if k in NOISE_FIELDS or v in ("", None, [], {}):
            continue
        if k == "creators":
            v = compact_creators(v)
        elif k == "children" and isinstance(v, list):
            v = [compact_child(c) for c in v]
        elif k == "attachments" and isinstance(v, list):
            v = [compact_child(c) for c in v]
        elif k == "tags" and isinstance(v, list):
            v = [t.get("tag", t) if isinstance(t, dict) else t for t in v]
        out[k] = v
    return out


def compact(command: str, result: Any, full: bool) -> Any:
    if isinstance(result, str):
        return result
    if command in LIST_COMMANDS and not full:
        items, header = result, ""
        if isinstance(result, dict) and "items" in result:
            items, header = result["items"], f"total {result.get('total', len(result['items']))}"
        if isinstance(result, dict) and "groups" in result:
            lines = [f"total {result.get('total')}"]
            for n, group in enumerate(result["groups"], 1):
                lines += [f"[{n}] " + summary_line(i) for i in group]
            return "\n".join(lines)
        if isinstance(items, list) and all(isinstance(i, dict) and "key" in i for i in items):
            lines = ([header] if header else []) + [summary_line(i) for i in items]
            return "\n".join(lines) if lines else "(none)"
        return result
    if command == "get":
        return compact_record(result)
    if command in ("attach", "import-prepared"):
        if isinstance(result, dict):
            item = result.get("item", result)
            out = {"key": item.get("key"), "title": item.get("title")}
            if item.get("collections"):
                out["collections"] = item["collections"]
            atts = result.get("attachments") or item.get("attachments") or item.get("children") or []
            out["attachments"] = [compact_child(a) for a in atts]
            return out
    return result


def render(result: Any, pretty: bool) -> str:
    if isinstance(result, str):
        return result
    if pretty:
        return json.dumps(result, ensure_ascii=False, indent=2)
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Accepted for compatibility; output is always JSON")
    parser.add_argument("--pretty", action="store_true", help="Indent JSON output for people")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, full: str | None = None) -> argparse.ArgumentParser:
        child = sub.add_parser(name)
        child.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
        child.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        child.add_argument("--raw", action="store_true",
                           help="Uncompacted bridge JSON (default output is compact)")
        if full:
            child.add_argument("--full", action="store_true", help=full)
        return child

    command("status")

    selected = command("selected", full="Complete records instead of one-line summaries")
    selected.add_argument("--children", action="store_true", help="Complete records with attachments and notes")

    get = command("get", full="Complete child records instead of summaries")
    get.add_argument("--key")
    get.add_argument("--id", type=int)
    get.add_argument("--library-id", type=int)
    get.add_argument("--children", action="store_true")

    find = command("find", full="Complete records instead of summaries")
    find.add_argument("query", nargs="?", help="A DOI, ISBN, or title (detected automatically)")
    find.add_argument("--doi")
    find.add_argument("--isbn")
    find.add_argument("--title")
    find.add_argument("--library-id", type=int)

    search = command("search", full="Complete records instead of summaries")
    search.add_argument("query", nargs="?", help="Omit to list top-level items, e.g. of a collection")
    search.add_argument("--library-id", type=int)
    search.add_argument("--collection-key", help="Only items in this collection")
    search.add_argument("--recursive", action="store_true", help="With --collection-key, include subcollections")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--offset", type=int, default=0)
    search.add_argument("--include-children", action="store_true", help="Return matching notes and attachments themselves")
    search.add_argument(
        "--mode",
        choices=SEARCH_MODES,
        default="titleCreatorYear",
        help="Use 'fields' to match DOI, ISBN, URL, and other fields",
    )
    search.add_argument("--tag")
    search.add_argument("--item-type")

    recent = command("recent", full="Complete records instead of summaries")
    recent.add_argument("--library-id", type=int)
    recent.add_argument("--limit", type=int, default=20)
    recent.add_argument("--include-children", action="store_true", help="List changed notes, attachments, and annotations")

    update = command("update", full="Return complete before and after records instead of the changes")
    update.add_argument("--key")
    update.add_argument("--id", type=int)
    update.add_argument("--library-id", type=int)
    update.add_argument("--patch", required=True)

    import_prepared = command("import-prepared")
    import_prepared.add_argument("--data", required=True, help="Zotero item JSON or @path")
    import_prepared.add_argument("--attachments", default="[]", help="Attachment JSON array or @path")
    import_prepared.add_argument("--collection-key", action="append", default=[])
    import_prepared.add_argument("--library-id", type=int)

    attach = command("attach")
    attach.add_argument("--key")
    attach.add_argument("--id", type=int)
    attach.add_argument("--library-id", type=int)
    attach.add_argument("--attachments", required=True, help="Attachment JSON array or @path")

    show = command("show")
    show.add_argument("--key", action="append", default=[])
    show.add_argument("--id", type=int, action="append", default=[])
    show.add_argument("--library-id", type=int)
    show.add_argument("--in-library", action="store_true", help="Show in the library root, not the current collection")

    rename = command("rename-attachments")
    rename.add_argument("--key", action="append", default=[], help="Attachment or parent item key; omit for the selection")
    rename.add_argument("--id", type=int, action="append", default=[])
    rename.add_argument("--library-id", type=int)
    rename.add_argument("--dry-run", action="store_true", help="Report the new names without renaming")

    bookmarks = command("bookmarks")
    bookmarks.add_argument("--key", action="append", default=[], help="PDF attachment or parent key; repeat for batches")
    bookmarks.add_argument("--id", type=int, action="append", default=[], help="PDF attachment or parent ID")
    bookmarks.add_argument("--library-id", type=int)
    bookmarks.add_argument("--refresh", action="store_true", help="Update titles of uniquely matched existing bookmarks")
    bookmarks.add_argument("--apply", action="store_true", help="Write verified bookmarks into the existing attachment")
    bookmarks.add_argument("--choices", help="Reviewed candidate IDs, levels, and optional titles as JSON or @file; one PDF only")

    collections = command("collections")
    collections.add_argument("--library-id", type=int)
    collections.add_argument("--under", metavar="KEY", help="Only the subtree below this collection")
    collections.add_argument("--match", metavar="TEXT", help="Collections whose name contains TEXT, with their paths")
    collections.add_argument("--depth", type=int, help="Levels to show; deeper ones are counted as [+N]")
    collections.add_argument("--flat", action="store_true", help="JSON list instead of the outline")

    duplicates = command("duplicates", full="Complete records instead of summaries")
    duplicates.add_argument("--library-id", type=int)
    duplicates.add_argument("--limit", type=int, default=20)
    duplicates.add_argument("--offset", type=int, default=0)

    trash = command("trash")
    trash.add_argument("--key")
    trash.add_argument("--id", type=int)
    trash.add_argument("--library-id", type=int)
    trash.add_argument("--yes", action="store_true", help="Confirm recoverable deletion")

    restore = command("restore")
    restore.add_argument("--key")
    restore.add_argument("--id", type=int)
    restore.add_argument("--library-id", type=int)

    update_bridge = command("self-update")
    update_bridge.add_argument("xpi", help="Path to a built zotero-codex-bridge-<version>.xpi")
    update_bridge.add_argument("--allow-same-version", action="store_true", help="Reinstall the running version")

    collect = command("collect")
    collect.add_argument("--collection-key", required=True)
    collect.add_argument("--key", nargs="+", required=True, help="Item keys to add (or remove with --remove)")
    collect.add_argument("--remove", action="store_true")

    text = command("text")
    text.add_argument("--key", nargs="+", required=True, help="Parent item keys")
    text.add_argument("--out", required=True, help="Directory for <KEY>.txt (pdftotext -layout)")

    raw = command("raw")
    raw.add_argument("action")
    raw.add_argument("--input", default="{}")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "status":
        result = call("status")
    elif args.command == "selected":
        result = call("selection.get", {"children": args.children, "full": args.full})
    elif args.command == "get":
        result = call("item.get", {"item": item_ref(args), "children": args.children, "full": args.full})
    elif args.command == "find":
        result = call("items.find", find_input(args))
    elif args.command == "search":
        if args.recursive and not args.collection_key:
            raise BridgeError("--recursive requires --collection-key")
        result = call("items.search", {
            "query": args.query,
            "libraryID": args.library_id,
            "limit": args.limit,
            "offset": args.offset,
            "mode": args.mode,
            "tag": args.tag,
            "itemType": args.item_type,
            "collection": {"key": args.collection_key} if args.collection_key else None,
            "recursive": args.recursive,
            "includeChildren": args.include_children,
            "full": args.full,
        })
    elif args.command == "recent":
        result = call("items.recent", {
            "libraryID": args.library_id,
            "limit": args.limit,
            "includeChildren": args.include_children,
            "full": args.full,
        })
    elif args.command == "update":
        result = call("item.update", {
            "item": item_ref(args),
            "patch": read_json(args.patch, "--patch"),
            "full": args.full,
        })
    elif args.command == "import-prepared":
        attachments = read_json(args.attachments, "--attachments")
        if not isinstance(attachments, list):
            raise BridgeError("--attachments must be a JSON array")
        data = read_json(args.data, "--data")
        if isinstance(data, dict) and isinstance(data.get("fields"), dict):
            # Accept the update-patch shape {"itemType", "fields": {...}} too.
            data = {**{k: v for k, v in data.items() if k != "fields"}, **data["fields"]}
        result = call("item.importPrepared", {
            "data": data,
            "attachments": attachments,
            "collections": [{"key": key} for key in args.collection_key],
            "libraryID": args.library_id,
        }, timeout=IMPORT_TIMEOUT)
    elif args.command == "attach":
        attachments = read_json(args.attachments, "--attachments")
        if not isinstance(attachments, list) or not attachments:
            raise BridgeError("--attachments must be a non-empty JSON array")
        result = call("item.attach", {
            "item": item_ref(args),
            "attachments": attachments,
        }, timeout=IMPORT_TIMEOUT)
    elif args.command == "show":
        refs = item_refs(args)
        if not refs:
            raise BridgeError("show requires --key or --id")
        result = call("items.select", {"items": refs, "inLibraryRoot": args.in_library})
    elif args.command == "rename-attachments":
        result = call("attachments.rename", {"items": item_refs(args) or None, "dryRun": args.dry_run})
    elif args.command == "collections":
        if args.flat and (args.under or args.match or args.depth):
            raise BridgeError("--flat cannot be combined with --under, --match, or --depth")
        result = call("collections.list", {
            "libraryID": args.library_id,
            "format": "flat" if args.flat else "tree",
            "under": args.under,
            "match": args.match,
            "depth": args.depth,
        })
    elif args.command == "duplicates":
        result = call("duplicates.find", {
            "libraryID": args.library_id,
            "limit": args.limit,
            "offset": args.offset,
            "full": args.full,
        })
    elif args.command == "trash":
        if not args.yes:
            raise BridgeError("Refusing recoverable deletion without --yes")
        ref = item_ref(args)
        result = call("items.trash", {"items": [ref] if ref else None})
    elif args.command == "restore":
        ref = item_ref(args)
        result = call("items.restore", {"items": [ref] if ref else None})
    elif args.command == "self-update":
        result = self_update(args.xpi, args.allow_same_version)
    elif args.command == "collect":
        op = "collectionsRemove" if args.remove else "collectionsAdd"
        updates = [{"item": {"key": k}, "patch": {op: [args.collection_key]}} for k in args.key]
        changed = call("items.update", {"updates": updates})
        result = {"changed": len([c for c in changed if c.get("changed")]) if isinstance(changed, list) else changed,
                  "of": len(args.key)}
    elif args.command == "text":
        import subprocess
        out = Path(args.out).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        lines = []
        for k in args.key:
            item = call("item.get", {"item": {"key": k}, "children": True})
            pdfs = [c for c in item.get("children") or [] if c.get("contentType") == "application/pdf"]
            files = sorted(STORAGE.joinpath(pdfs[0]["key"]).glob("*.pdf")) if pdfs else []
            if not files:
                lines.append(f"{k} | no PDF")
                continue
            target = out / f"{k}.txt"
            subprocess.run(["pdftotext", "-layout", str(files[0]), str(target)], capture_output=True)
            size = target.stat().st_size if target.exists() else 0
            lines.append(f"{k} | {size // 1000} KB | {target}" if size else f"{k} | pdftotext failed")
        result = "\n".join(lines)
    elif args.command == "bookmarks":
        refs = item_refs(args)
        payload = {"apply": args.apply}
        if args.refresh:
            payload["refresh"] = True
        if refs:
            payload["items"] = refs
        if args.choices is not None:
            payload["choices"] = read_json(args.choices, "--choices")
        result = call("attachments.bookmark", payload, timeout=BOOKMARK_TIMEOUT)
        if not (args.raw or args.json or args.pretty):
            lines = []
            for entry in result:
                suffix = entry.get("error", "")
                if entry.get("count"):
                    label = "title updates" if args.refresh else "bookmarks"
                    suffix = f"{entry['count']} {label}"
                if entry.get("unresolved"):
                    suffix += f" ({entry['unresolved']} unresolved)"
                if entry.get("titleWarnings"):
                    suffix += f" ({len(entry['titleWarnings'])} titles to review)"
                lines.append(" | ".join(filter(None, [entry["key"], entry["status"], suffix])))
                if not args.apply:
                    changes = {change["id"]: change["oldTitle"] for change in entry.get("changes", [])}
                    for candidate in entry.get("candidates", []):
                        page = candidate["page"] if candidate["page"] is not None else "?"
                        mark = "" if candidate.get("suggested", True) else " (review destination)"
                        if "titleReview" in candidate:
                            mark += " (review title)"
                        old = changes.get(candidate["id"])
                        label = f"{old} → {candidate['title']}" if old is not None else candidate["title"]
                        lines.append(f"  {candidate['id']} depth {candidate['level']} p{page} {label}{mark}")
            print("\n".join(lines) if lines else "No eligible PDF attachments")
        else:
            print(render(result, args.pretty))
        return int(any(entry["status"] == "error" for entry in result))
    elif args.command == "raw":
        timeout = {
            "item.importPrepared": IMPORT_TIMEOUT,
            "item.attach": IMPORT_TIMEOUT,
            "attachments.bookmark": BOOKMARK_TIMEOUT,
        }.get(args.action, DEFAULT_TIMEOUT)
        result = call(args.action, read_json(args.input, "--input"), timeout=timeout)
    else:
        parser.error("Unknown command")

    if not (args.raw or args.json):
        result = compact(args.command, result,
                         bool(getattr(args, "full", False) or getattr(args, "children", False)))
    print(render(result, args.pretty))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BridgeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
