import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


CLI_PATH = Path(__file__).parents[1] / "skill" / "scripts" / "zotero_bridge.py"
SPEC = importlib.util.spec_from_file_location("zotero_bridge", CLI_PATH)
zotero_bridge = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(zotero_bridge)


class JsonInputTests(unittest.TestCase):
    def test_reads_json_from_at_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "item.json"
            path.write_text('{"itemType":"report"}', encoding="utf-8")
            self.assertEqual(
                zotero_bridge.read_json(f"@{path}", "--data"),
                {"itemType": "report"},
            )


class AttachCommandTests(unittest.TestCase):
    def test_builds_attach_request(self):
        argv = [
            str(CLI_PATH),
            "attach",
            "--key",
            "ABCD2345",
            "--attachments",
            '[{"path":"/tmp/paper.pdf"}]',
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(zotero_bridge, "call", return_value={}) as call,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(zotero_bridge.main(), 0)

        call.assert_called_once_with(
            "item.attach",
            {"item": {"key": "ABCD2345"}, "attachments": [{"path": "/tmp/paper.pdf"}]},
            timeout=zotero_bridge.IMPORT_TIMEOUT,
        )

    def test_rejects_empty_attachments(self):
        argv = [str(CLI_PATH), "attach", "--attachments", "[]"]
        with mock.patch.object(sys, "argv", argv):
            with self.assertRaisesRegex(zotero_bridge.BridgeError, "non-empty JSON array"):
                zotero_bridge.main()


def run_cli(*args):
    with (
        mock.patch.object(sys, "argv", [str(CLI_PATH), *args]),
        mock.patch.object(zotero_bridge, "call", return_value={}) as call,
        mock.patch("builtins.print"),
    ):
        zotero_bridge.main()
    return call


class BookmarksCommandTests(unittest.TestCase):
    def test_previews_multiple_keys_by_default(self):
        call = run_cli("bookmarks", "--key", "AAAA1111", "--key", "BBBB2222", "--json")
        call.assert_called_once_with(
            "attachments.bookmark",
            {"apply": False, "items": [{"key": "AAAA1111"}, {"key": "BBBB2222"}]},
            timeout=zotero_bridge.BOOKMARK_TIMEOUT,
        )

    def test_refresh_previews_existing_titles_by_default(self):
        call = run_cli("bookmarks", "--key", "AAAA1111", "--refresh", "--json")
        call.assert_called_once_with(
            "attachments.bookmark",
            {"apply": False, "refresh": True, "items": [{"key": "AAAA1111"}]},
            timeout=zotero_bridge.BOOKMARK_TIMEOUT,
        )

    def test_can_apply_reviewed_candidate_ids(self):
        call = run_cli("bookmarks", "--key", "AAAA1111", "--apply", "--choices", '[{"id":3,"level":2}]')
        call.assert_called_once_with(
            "attachments.bookmark",
            {"apply": True, "items": [{"key": "AAAA1111"}], "choices": [{"id": 3, "level": 2}]},
            timeout=zotero_bridge.BOOKMARK_TIMEOUT,
        )


class ShowSearchRenameCommandTests(unittest.TestCase):
    def test_show_selects_given_keys(self):
        call = run_cli("show", "--key", "AAAA1111", "--key", "BBBB2222", "--in-library")
        call.assert_called_once_with("items.select", {
            "items": [{"key": "AAAA1111"}, {"key": "BBBB2222"}],
            "inLibraryRoot": True,
        })

    def test_show_requires_a_ref(self):
        with self.assertRaisesRegex(zotero_bridge.BridgeError, "requires --key or --id"):
            run_cli("show")

    def test_search_lists_a_collection_without_a_query(self):
        call = run_cli("search", "--collection-key", "COLL1234", "--recursive")
        input_data = call.call_args.args[1]
        self.assertIsNone(input_data["query"])
        self.assertEqual(input_data["collection"], {"key": "COLL1234"})
        self.assertTrue(input_data["recursive"])

    def test_recursive_requires_a_collection(self):
        with self.assertRaisesRegex(zotero_bridge.BridgeError, "--recursive requires --collection-key"):
            run_cli("search", "--recursive")

    def test_rename_defaults_to_selection(self):
        call = run_cli("rename-attachments", "--dry-run")
        call.assert_called_once_with("attachments.rename", {"items": None, "dryRun": True})

    def test_rename_given_keys(self):
        call = run_cli("rename-attachments", "--key", "AAAA1111", "--library-id", "2")
        call.assert_called_once_with(
            "attachments.rename", {"items": [{"key": "AAAA1111", "libraryID": 2}], "dryRun": False}
        )


class ImportPreparedCommandTests(unittest.TestCase):
    def test_builds_import_request(self):
        argv = [
            str(CLI_PATH),
            "import-prepared",
            "--data",
            '{"itemType":"report","title":"A paper"}',
            "--attachments",
            '[{"path":"/tmp/paper.pdf","contentType":"application/pdf"}]',
            "--collection-key",
            "ABCD2345",
            "--json",
        ]
        expected = {
            "data": {"itemType": "report", "title": "A paper"},
            "attachments": [
                {"path": "/tmp/paper.pdf", "contentType": "application/pdf"}
            ],
            "collections": [{"key": "ABCD2345"}],
            "libraryID": None,
        }
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(
                zotero_bridge,
                "call",
                return_value={"item": {"key": "ITEMKEY"}},
            ) as call,
            mock.patch("builtins.print") as output,
        ):
            self.assertEqual(zotero_bridge.main(), 0)

        call.assert_called_once_with(
            "item.importPrepared", expected, timeout=zotero_bridge.IMPORT_TIMEOUT
        )
        rendered = json.loads(output.call_args.args[0])
        self.assertEqual(rendered["item"]["key"], "ITEMKEY")

    def test_flattens_update_patch_shape(self):
        argv = [
            str(CLI_PATH),
            "import-prepared",
            "--data",
            '{"itemType":"report","fields":{"title":"A paper","date":"2026"}}',
            "--attachments",
            "[]",
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(zotero_bridge, "call", return_value={}) as call,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(zotero_bridge.main(), 0)

        sent = call.call_args.args[1]["data"]
        self.assertEqual(sent, {"itemType": "report", "title": "A paper", "date": "2026"})

    def test_rejects_non_array_attachments(self):
        argv = [
            str(CLI_PATH),
            "import-prepared",
            "--data",
            '{"itemType":"report"}',
            "--attachments",
            "{}",
        ]
        with mock.patch.object(sys, "argv", argv):
            with self.assertRaisesRegex(
                zotero_bridge.BridgeError,
                "--attachments must be a JSON array",
            ):
                zotero_bridge.main()


class SearchCommandTests(unittest.TestCase):
    def test_fields_mode_for_doi(self):
        argv = [str(CLI_PATH), "search", "10.1234/abcd", "--mode", "fields"]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(zotero_bridge, "call", return_value=[]) as call,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(zotero_bridge.main(), 0)
        self.assertEqual(call.call_args.args[1]["mode"], "fields")


class CallErrorTests(unittest.TestCase):
    def call_with(self, error, **kwargs):
        with (
            mock.patch.object(zotero_bridge, "token", return_value="t"),
            mock.patch.object(zotero_bridge.urllib.request, "urlopen", side_effect=error),
        ):
            with self.assertRaises(zotero_bridge.BridgeError) as raised:
                zotero_bridge.call("item.importPrepared", {}, **kwargs)
        return str(raised.exception)

    def test_timeout_says_zotero_may_still_be_working(self):
        message = self.call_with(TimeoutError("timed out"), timeout=600)
        self.assertIn("timed out after 600s", message)
        self.assertIn("before retrying", message)

    def test_wrapped_connect_timeout(self):
        message = self.call_with(zotero_bridge.urllib.error.URLError(TimeoutError("timed out")))
        self.assertIn("timed out", message)

    def test_sandbox_permission_error(self):
        error = zotero_bridge.urllib.error.URLError(PermissionError(1, "Operation not permitted"))
        self.assertIn("sandbox", self.call_with(error))

    def test_connection_refused_is_unavailable(self):
        error = zotero_bridge.urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
        self.assertIn("unavailable", self.call_with(error))

    def test_import_uses_long_timeout(self):
        argv = [str(CLI_PATH), "import-prepared", "--data", '{"itemType":"report"}']
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(zotero_bridge, "call", return_value={}) as call,
            mock.patch("builtins.print"),
        ):
            zotero_bridge.main()
        self.assertEqual(call.call_args.kwargs["timeout"], zotero_bridge.IMPORT_TIMEOUT)


class SelfUpdateTests(unittest.TestCase):
    def test_waits_for_new_version(self):
        responses = [
            {"scheduled": True, "fromVersion": "0.2.3", "toVersion": "0.2.4"},
            zotero_bridge.BridgeError("Bridge request failed (404): gone"),
            {"bridgeVersion": "0.2.3"},
            {"bridgeVersion": "0.2.4"},
        ]

        def fake_call(action, input_data=None, timeout=None):
            response = responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        with (
            mock.patch.object(zotero_bridge, "call", side_effect=fake_call) as call,
            mock.patch.object(zotero_bridge.time, "sleep"),
        ):
            result = zotero_bridge.self_update("/repo/build/zotero-codex-bridge-0.2.4.xpi", False)
        self.assertTrue(result["installed"])
        self.assertEqual(call.call_args_list[0].args[0], "bridge.update")
        self.assertEqual(responses, [])

    def test_gives_up_when_version_never_changes(self):
        def fake_call(action, input_data=None, timeout=None):
            if action == "bridge.update":
                return {"scheduled": True, "fromVersion": "0.2.3", "toVersion": "0.2.4"}
            return {"bridgeVersion": "0.2.3"}

        with (
            mock.patch.object(zotero_bridge, "call", side_effect=fake_call),
            mock.patch.object(zotero_bridge.time, "sleep"),
            mock.patch.object(zotero_bridge.time, "monotonic", side_effect=[0, 0, 100]),
        ):
            with self.assertRaisesRegex(zotero_bridge.BridgeError, "did not report bridge 0.2.4"):
                zotero_bridge.self_update("/x/zotero-codex-bridge-0.2.4.xpi", False)


class CompactOutputTests(unittest.TestCase):
    def run_and_print(self, *args, result):
        with (
            mock.patch.object(sys, "argv", [str(CLI_PATH), *args]),
            mock.patch.object(zotero_bridge, "call", return_value=result),
            mock.patch("builtins.print") as output,
        ):
            zotero_bridge.main()
        return output.call_args.args[0]

    def test_json_is_compact_by_default(self):
        self.assertEqual(self.run_and_print("status", result={"a": [1, 2]}), '{"a":[1,2]}')

    def test_pretty_indents(self):
        self.assertIn("\n  ", self.run_and_print("--pretty", "status", result={"a": 1}))
        self.assertIn("\n  ", self.run_and_print("status", "--pretty", result={"a": 1}))

    def test_text_results_print_as_is(self):
        self.assertEqual(self.run_and_print("collections", result="KEY Name"), "KEY Name")


class FindCommandTests(unittest.TestCase):
    def lookup(self, *args):
        return run_cli("find", *args).call_args.args[1]

    def test_detects_doi(self):
        self.assertEqual(self.lookup("https://doi.org/10.1234/ab.c")["doi"], "https://doi.org/10.1234/ab.c")

    def test_detects_isbn(self):
        self.assertEqual(self.lookup("978-0-262-03384-8")["isbn"], "978-0-262-03384-8")

    def test_other_text_is_a_title(self):
        lookup = self.lookup("The Effects of Buy American")
        self.assertEqual(lookup["title"], "The Effects of Buy American")
        self.assertNotIn("doi", lookup)

    def test_combines_flags(self):
        lookup = self.lookup("--doi", "10.1/x", "--title", "A paper")
        self.assertEqual((lookup["doi"], lookup["title"]), ("10.1/x", "A paper"))

    def test_requires_something(self):
        with self.assertRaisesRegex(zotero_bridge.BridgeError, "requires a DOI, ISBN, or title"):
            run_cli("find")


class CollectionsCommandTests(unittest.TestCase):
    def test_defaults_to_tree(self):
        input_data = run_cli("collections", "--depth", "2").call_args.args[1]
        self.assertEqual((input_data["format"], input_data["depth"]), ("tree", 2))

    def test_flat_rejects_tree_options(self):
        with self.assertRaisesRegex(zotero_bridge.BridgeError, "--flat cannot be combined"):
            run_cli("collections", "--flat", "--match", "x")


if __name__ == "__main__":
    unittest.main()
