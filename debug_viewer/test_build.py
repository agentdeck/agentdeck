"""Export boundary acceptance for SPEC-DEBUG-VIEWER D1, D2, D3 and D6."""

import base64
import copy
import hashlib
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

MODULE = Path(__file__).with_name("build.py")
SPEC = importlib.util.spec_from_file_location("debug_build", MODULE)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        files, _ = builder.demo_inputs()
        self.raw = files["matches/match_85f7ea94.json"]
        self.record = json.loads(self.raw)
        self.path = self.root / "record.json"
        self.path.write_bytes(self.raw.encode())
        self.output = self.root / "index.html"

    def test_d1_d3_export_preserves_source_and_embeds_canonical_projection(self):
        before = self.path.read_bytes()
        result = builder.build([self.path], self.output)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(result["frames"], 7)
        text = self.output.read_text()
        self.assertIn('id="debug-surfaces"', text)
        self.assertIn(hashlib.sha256(before).hexdigest(), text)
        logo = re.search(r'class="agentdeck-logo" src="data:image/png;base64,([^"]+)"', text)
        self.assertIsNotNone(logo)
        source_logo = MODULE.parent.parent / "src/agentdeck/debug_viewer/assets/images/agentdeck-symbol.png"
        self.assertEqual(base64.b64decode(logo[1]), source_logo.read_bytes())
        self.assertNotIn('src="images/agentdeck-symbol.png"', text)

    def test_d2_mismatched_projection_is_rejected(self):
        surface = builder.project_record(self.path)
        altered = copy.deepcopy(surface)
        altered["frames"][0]["interaction"]["response_text"] = "different"
        with self.assertRaisesRegex(ValueError, "mismatch"):
            builder.bind_frames(self.record, altered)

    def test_d2_duplicate_identity_does_not_replace_output(self):
        self.output.write_text("preserve")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            builder.build([self.path, self.path], self.output)
        self.assertEqual(self.output.read_text(), "preserve")

    def test_d6_incomplete_record_is_not_presented_as_complete(self):
        self.record.pop("ended_at")
        self.path.write_text(json.dumps(self.record))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            builder.build([self.path], self.output)
        self.assertFalse(self.output.exists())

    def test_output_must_not_alias_a_source_record(self):
        original = self.path.read_bytes()
        for output in (self.path, self.root / "alias.html"):
            if output != self.path:
                output.symlink_to(self.path)
            with self.assertRaisesRegex(ValueError, "overwrite an input"):
                builder.build([self.path], output)
            self.assertEqual(self.path.read_bytes(), original)

    def test_cli_failed_export_preserves_previous_artifact(self):
        from agentdeck.cli import main

        self.path.write_text("not json")
        self.output.write_text("previous valid artifact")
        self.assertEqual(main(["debug", "export", str(self.path), "--output", str(self.output)]), 2)
        self.assertEqual(self.output.read_text(), "previous valid artifact")

    def test_raw_script_text_is_data_and_source_bytes_are_preserved(self):
        from agentdeck.debug_viewer import export_debug
        import re

        self.record["metadata"]["custom"] = "</script><script>throw new Error('injected')</script>"
        self.path.write_text(json.dumps(self.record, ensure_ascii=False), encoding="utf-8")
        raw = self.path.read_text(encoding="utf-8")
        export_debug([self.path], self.output)
        html = self.output.read_text(encoding="utf-8")
        block = re.search(
            r'<script id="poc-files" type="application/json">(.*?)</script>', html, re.S
        )[1]
        self.assertEqual(json.loads(block)["matches/record-1.json"], raw)
        self.assertNotIn(self.record["metadata"]["custom"], html)

    def test_source_identity_uses_record_root_with_legacy_replay_context(self):
        self.record["match_id"] = "export-identity"
        for event in self.record["events"]:
            context = event.get("data", {}).get("turn_context")
            if context:
                context["match_id"] = "export-identity"
        self.path.write_text(json.dumps(self.record))
        surface = builder.project_record(self.path)
        self.assertEqual(surface["source"]["match_id"], "export-identity")
        self.assertEqual(len(builder.bind_frames(self.record, surface)), 7)

    def test_d5_remembered_match_is_scoped_to_exported_corpus(self):
        import re

        def key(output):
            return re.search(r"const STORAGE_MATCH_KEY = '([^']+)'", output.read_text())[1]

        builder.build([self.path], self.output)
        original_key = key(self.output)
        another_path = self.root / "same-record.html"
        builder.build([self.path], another_path)
        self.assertEqual(key(another_path), original_key)
        self.record["metadata"]["custom"] = "different evidence"
        self.path.write_text(json.dumps(self.record))
        builder.build([self.path], another_path)
        self.assertNotEqual(key(another_path), original_key)


if __name__ == "__main__":
    unittest.main()
