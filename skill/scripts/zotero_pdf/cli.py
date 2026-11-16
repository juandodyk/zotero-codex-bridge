"""CLI wiring. Optional browser dependencies are loaded only when needed."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys

from .browser import PlaywrightChrome, SystemChrome
from .model import PDFError, UncertainImport, manifest_arg, parse_jobs, positive_number
from .publishers import PublisherRules
from .proxy import LoginRequired, ProxyBrowser, ProxySession, ProxySettings, checked_suffix, proxify
from .state import Journal, process_lock
from .workflow import Bridge, Options, Runner


CACHE = Path.home() / ".cache/zotero-codex-bridge"


def parser():
    result = argparse.ArgumentParser(description="Download publisher PDFs through Chrome; optionally attach to existing Zotero items. Prints compact JSON.")
    source = result.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", help="Jobs as inline JSON, @path, or path")
    source.add_argument("--key", help="Single job: parent Zotero item key (use with --doi and/or --url)")
    result.add_argument("--doi", help="Single job: DOI")
    result.add_argument("--url", action="append", default=[], help="Single job: direct PDF URL (repeatable)")
    result.add_argument("--library-id", type=int, help="Single job: group library ID")
    result.add_argument("--output", type=Path, default=CACHE / "pdfs", help="PDF cache and atomic report.json journal")
    result.add_argument("--browser", choices=["system", "playwright"],
                        default="system" if sys.platform == "darwin" else "playwright")
    result.add_argument("--chrome-history", type=Path, help="History file of the active Chrome profile (read-only)")
    result.add_argument("--downloads-dir", type=Path, default=Path.home() / "Downloads")
    result.add_argument("--profile", type=Path, default=CACHE / "automation-chrome",
                        help="Dedicated profile for optional Playwright Chrome")
    result.add_argument("--publisher-rules", type=Path, help="Override/extend named publisher rules with JSON")
    result.add_argument("--timeout", type=positive_number, default=45, help="Seconds per download (default: 45)")
    result.add_argument("--max-mb", type=positive_number, default=100, help="Reject PDFs larger than this (default: 100)")
    result.add_argument("--only", nargs="+", metavar="ID", help="Run only these job ids")
    result.add_argument("--attach", action="store_true", help="Attach to Zotero; otherwise download only")
    changes = result.add_mutually_exclusive_group()
    changes.add_argument("--replace", action="store_true", help="Trash only manifest-listed old attachments after attaching")
    changes.add_argument("--add", action="store_true", help="Allow an additional PDF when one already exists")
    result.add_argument("--retry-uncertain", action="store_true",
                        help="Explicitly retry an unconfirmed import; requires --attach --only after checking Zotero")
    result.add_argument("--foreground", action="store_true", help="Bring normal Chrome forward when opening the link")
    result.add_argument("--proxy", choices=["auto", "off", "washu"], default="auto",
                        help="auto: direct first (proxy first if it worked in the last 6h); washu: proxy only; off: direct only")
    result.add_argument("--proxy-suffix", default=".libproxy.washu.edu", help="EZproxy DNS suffix")
    result.add_argument("--login-timeout", type=positive_number, default=600,
                        help="Seconds to wait for you to complete SSO/Duo (default: 600)")
    result.add_argument("--no-login-wait", action="store_true",
                        help="Open required login, checkpoint and exit 3 instead of waiting")
    result.add_argument("--dry-run", action="store_true", help="Validate and print the plan; no browser, bridge, or cache changes")
    result.add_argument("--verbose", action="store_true", help="Progress messages on stderr")
    result.add_argument("--pretty", action="store_true", help="Indent JSON output for people")
    result.add_argument("--full", action="store_true", help="Per-job result list instead of ids grouped by status")
    # Accepted for compatibility: output is always JSON and progress is opt-in.
    result.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    result.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    return result


def compact(results):
    """Group job ids by status; only failures keep their message."""
    out = {}
    for r in results:
        if r["status"] == "failed":
            out.setdefault("failed", {})[r["id"]] = r["error"] + (" [login_pending]" if r.get("login_pending") else "")
        elif r["status"] == "downloaded" and r.get("path"):
            out.setdefault("downloaded", {})[r["id"]] = r["path"]
        else:
            out.setdefault(r["status"].replace("-", "_"), []).append(r["id"])
    return out


def emit(data, pretty=False):
    print(json.dumps(data, ensure_ascii=False, indent=2 if pretty else None,
                     separators=None if pretty else (",", ":")))


def single_job(args):
    job = {"zotero_key": args.key}
    if args.doi:
        job["doi"] = args.doi
    if args.url:
        job["pdf_urls"] = args.url
    if args.library_id is not None:
        job["library_id"] = args.library_id
    return parse_jobs([job])


def plan(job, rules, args, suffix):
    urls = rules.urls(job)
    entry = {"id": job.id, "key": job.zotero_key}
    if job.library_id is not None:
        entry["library_id"] = job.library_id
    if urls:
        entry["urls"] = [proxify(u, suffix) or u for u in urls] if args.proxy == "washu" else urls
    else:
        entry["discover"] = True
    if args.replace and job.replace_attachments:
        entry["trash"] = list(job.replace_attachments)
    return entry


def result_for(job, status, journal):
    result = {"id": job.id, "status": status}
    entry = journal.data["jobs"].get(job.id) or {}
    if status == "downloaded" and entry.get("path"):
        result["path"] = entry["path"]
    elif status == "attached" and entry.get("attachment_key"):
        result["key"] = entry["attachment_key"]
    return result


def main(argv=None):
    argument_parser = parser()
    args = argument_parser.parse_args(argv)
    if (args.replace or args.add or args.retry_uncertain) and not args.attach:
        argument_parser.error("--replace, --add, and --retry-uncertain require --attach")
    if args.retry_uncertain and not args.only:
        argument_parser.error("--retry-uncertain requires --only to limit the retry scope")
    if args.key and not (args.doi or args.url):
        argument_parser.error("--key requires --doi or --url")
    if args.manifest and (args.doi or args.url or args.library_id is not None):
        argument_parser.error("--doi, --url, and --library-id are for single jobs with --key")
    browser = None
    try:
        jobs = manifest_arg(args.manifest) if args.manifest else single_job(args)
        if args.only:
            missing = set(args.only) - {job.id for job in jobs}
            if missing:
                raise PDFError("Unknown --only id(s): " + ", ".join(sorted(missing)))
            jobs = [job for job in jobs if job.id in args.only]
        rules = PublisherRules(args.publisher_rules)
        proxy_settings = ProxySettings(mode=args.proxy, suffix=checked_suffix(args.proxy_suffix),
                                       login_timeout=args.login_timeout, wait_for_login=not args.no_login_wait)
        if args.dry_run:
            emit({"jobs": [plan(job, rules, args, proxy_settings.suffix) for job in jobs]}, args.pretty)
            return 0
        # Private local caches; does not modify Chrome/user profile permissions.
        previous_umask = os.umask(0o077)
        try:
            with ExitStack() as stack:
                # One downloader at a time, including different --output dirs.
                stack.enter_context(process_lock(CACHE / "downloader.lock"))
                output = args.output.expanduser().resolve()
                stack.enter_context(process_lock(output / ".lock"))
                journal = Journal(output)
                settings = {"timeout": args.timeout, "max_bytes": int(args.max_mb * 1024 * 1024)}
                browser = (SystemChrome(history=args.chrome_history, downloads=args.downloads_dir,
                                        foreground=args.foreground, **settings) if args.browser == "system"
                           else PlaywrightChrome(profile=args.profile, **settings))
                identity = (str(args.profile.expanduser().resolve()) if args.browser == "playwright"
                            else str(getattr(getattr(browser, "history", None), "path", args.chrome_history or "default")))
                session = ProxySession(CACHE / "ezproxy-session.json", args.browser + ":" + identity,
                                       proxy_settings.suffix)
                browser = ProxyBrowser(browser, session, proxy_settings)
                options = Options(attach=args.attach, replace=args.replace, add=args.add,
                                  retry_uncertain=args.retry_uncertain, max_bytes=settings["max_bytes"])
                def log(message):
                    if args.verbose:
                        print(message, file=sys.stderr, flush=True)
                runner = Runner(journal, browser, rules, Bridge() if args.attach else None, options, log)
                runner.preflight(jobs)
                results = []
                for job in jobs:
                    try:
                        status = runner.run_job(job)
                        journal.entry(job).pop("error", None)
                        journal.save()
                        results.append(result_for(job, status, journal))
                        log(f"{job.id}: {status}")
                    except Exception as error:
                        message = str(error) if isinstance(error, (PDFError, OSError)) else type(error).__name__
                        # Preserve a pending journal rather than resetting it on error.
                        entry = journal.data["jobs"].get(job.id)
                        if isinstance(entry, dict):
                            entry["error"] = message
                            journal.save()
                        results.append({"id": job.id, "status": "failed", "error": message})
                        if isinstance(error, LoginRequired):
                            results[-1]["login_pending"] = True
                        if isinstance(error, (UncertainImport, LoginRequired)):
                            results.extend({"id": rest.id, "status": "not-run"}
                                           for rest in jobs[len(results):])
                            break  # No more writes while an import is uncertain.
                failed = sum(r["status"] in {"failed", "not-run"} for r in results)
                if args.full:
                    summary = {"ok": not failed, "results": results}
                    if failed:
                        summary["report"] = str(journal.path)
                else:
                    summary = {"ok": not failed, **compact(results)}
                emit(summary, args.pretty)
                return 3 if any(r.get("login_pending") for r in results) else (1 if failed else 0)
        finally:
            try:
                if browser:
                    browser.close()
            finally:
                os.umask(previous_umask)
    except KeyboardInterrupt:
        emit({"ok": False, "error": "interrupted; rerun the same command to resume"})
        return 130
    except Exception as error:
        message = str(error) if isinstance(error, (PDFError, OSError)) else f"{type(error).__name__}: {error}"
        emit({"ok": False, "error": message}, args.pretty)
        return 1
