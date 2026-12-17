import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapter"))
from field_support import answer
from unittest.mock import patch


class PublicExamples(unittest.TestCase):
    def run_example(self, script, filename, *args):
        result = subprocess.check_output([
            sys.executable, "-I", "-B", "-X", "utf8",
            ROOT / "skills/plc-commissioning/scripts" / script,
            ROOT / "examples" / filename, *args,
        ], text=True, encoding="utf-8")
        return [json.loads(line) for line in result.splitlines()]

    def test_match_is_only_a_candidate(self):
        result, = self.run_example("pn_delta.py", "devices.json")
        self.assertEqual(result["result"], "candidate_only")
        self.assertEqual(result["candidate"], "02:00:00:00:00:02")

    def test_gap_and_pulse(self):
        events = self.run_example("io_edges.py", "events.jsonl", "--point", "I10.2", "--active", "1")
        self.assertEqual([i["kind"] for i in events], ["baseline", "edge", "edge", "gap"])
        self.assertEqual(events[2]["observed_ms"], 200)

    def test_demo_is_not_live(self):
        with patch.dict("os.environ", FF_FIELD_CATALOG=str(ROOT / "examples/field-guide.json")):
            note = answer("DEMO", "A", "alarm", alarm=17)
            self.assertEqual(note["status"], "example")
            self.assertFalse(note["live_sample"])
            self.assertFalse(note["write_performed"])
            self.assertEqual(answer("other", "A", "alarm", alarm=17)["status"], "needs_engineering_read")
            self.assertEqual(answer("DEMO", "A", "alarm", alarm=17, displayed_code=9)["status"], "conflict")
