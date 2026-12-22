import json
import unittest
from pathlib import Path

from settings import validate


class Config(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(
            Path(__file__).with_name("server.example.json").read_text()
        )

    def test_reject_privilege_overlap(self):
        self.cfg["loa"] = self.cfg["ranks"][7]
        with self.assertRaises(ValueError):
            validate(self.cfg)

    def test_reject_missing_ec(self):
        self.cfg["certifications"].pop("210")
        with self.assertRaises(ValueError):
            validate(self.cfg)

    def test_example_not_live(self):
        with self.assertRaises(ValueError):
            validate(self.cfg, live=True)

    def test_recruit_is_optional_and_distinct(self):
        self.cfg.pop("recruit", None)
        validate(self.cfg)
        self.cfg["recruit"] = 118
        validate(self.cfg)
        self.cfg["recruit"] = self.cfg["ranks"][0]
        with self.assertRaises(ValueError):
            validate(self.cfg)
        self.cfg["recruit"] = "118"
        with self.assertRaises(ValueError):
            validate(self.cfg)
