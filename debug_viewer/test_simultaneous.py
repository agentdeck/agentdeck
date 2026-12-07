"""Source binding and export acceptance for simultaneous decision/resolution facts."""

import copy
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

from agentdeck.debug_viewer import export_debug
from agentdeck.debug_viewer.export import bind_frames, bind_resolutions, project_record

spec = importlib.util.spec_from_file_location(
    "simultaneous_fixture", Path(__file__).with_name("simultaneous_fixture.py")
)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class SimultaneousExportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "record.json"

    def test_six_decisions_bind_to_two_exact_joint_resolutions(self):
        record = fixture.record_fixture()
        self.path.write_text(json.dumps(record))
        source = self.path.read_bytes()
        surface = project_record(self.path)
        self.assertEqual(bind_frames(record, surface), [0, 1, 2, 4, 5, 6])
        self.assertEqual(bind_resolutions(record, surface), [3, 7])
        output = self.root / "debug.html"
        export_debug([self.path], output)
        self.assertEqual(self.path.read_bytes(), source)
        embedded = json.loads(
            re.search(
                r'<script id="debug-surfaces" type="application/json">(.*?)</script>',
                output.read_text(),
                re.S,
            )[1]
        )
        bundle = next(iter(embedded.values()))
        self.assertEqual(bundle["resolutionEventIndexes"], [3, 7])
        self.assertEqual(len(bundle["surface"]["frames"]), 6)
        self.assertEqual(len(bundle["surface"]["resolutions"]), 2)

    def test_resolution_source_mismatch_or_missing_projection_is_rejected(self):
        record = fixture.record_fixture()
        self.path.write_text(json.dumps(record))
        surface = project_record(self.path)
        altered = copy.deepcopy(surface)
        altered["resolutions"][0]["decision_ids"] = ["not-source"]
        with self.assertRaisesRegex(ValueError, "mismatch"):
            bind_resolutions(record, altered)
        altered = copy.deepcopy(surface)
        altered["resolutions"].pop()
        with self.assertRaisesRegex(ValueError, "count mismatch"):
            bind_resolutions(record, altered)
        altered = copy.deepcopy(surface)
        altered["frames"][0]["decision_id"] = "not-source"
        with self.assertRaisesRegex(ValueError, "decision_id"):
            bind_frames(record, altered)

    def test_failed_collection_exports_prior_decision_without_resolution(self):
        record = fixture.record_fixture(unresolved=True)
        self.path.write_text(json.dumps(record))
        surface = project_record(self.path)
        self.assertEqual(bind_frames(record, surface), [0])
        self.assertEqual(bind_resolutions(record, surface), [])
        self.assertEqual(surface["frames"][0]["interaction"]["response_text"], "ACTION: A")
        self.assertEqual(surface["match"]["final_state"], {"round": 0, "choices": {}})
        export_debug([self.path], self.root / "debug.html")


if __name__ == "__main__":
    unittest.main()
