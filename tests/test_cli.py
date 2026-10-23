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

        call.assert_called_once_with("item.importPrepared", expected)
        rendered = json.loads(output.call_args.args[0])
        self.assertEqual(rendered["item"]["key"], "ITEMKEY")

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


if __name__ == "__main__":
    unittest.main()
