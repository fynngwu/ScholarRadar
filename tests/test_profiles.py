import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scholarradar.settings import active_config, read_settings, save_settings
from scholarradar.prefilter import rank
from scholarradar.batch import DEFAULT_TASK
from scholarradar.knowledge import DEEP_SCHEMA


class ProfileTests(TestCase):
    def test_retired_settings_cannot_override_live_rules(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for name in ("settings.json", "settings-llm-serving.json"):
            (root / name).write_text(json.dumps({"historical_budget": 20}))
        self.assertEqual(active_config(root)["historical_budget"], 5)
        save_settings(root, {"frontier_budget": 7, "historical_budget": 0})
        self.assertEqual(read_settings(root)["frontier_budget"], 7)
        self.assertEqual(sum(read_settings(root)["interests"].values()), 100)
        with self.assertRaises(ValueError):
            rank([], {"frontier_budget": 31, "historical_budget": 0})

    def test_no_aesthetic_grade(self):
        self.assertNotIn("costly", DEFAULT_TASK)
        self.assertIn("analysis", DEEP_SCHEMA["properties"])
