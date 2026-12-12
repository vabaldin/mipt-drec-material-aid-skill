import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aid import Broker


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.case = self.root / "example"
        self.case.mkdir(mode=0o700)
        self.broker = Broker(self.root)

    def call(self, operation, **extra):
        return self.broker({"operation": operation, "case_id": "example", **extra})

    def test_denies_unknown_fields_and_paths(self):
        with self.assertRaises(ValueError):
            self.call("status", peer="unapproved")
        with self.assertRaises(ValueError):
            self.broker({"operation": "receipts", "case_id": "../example"})

    def test_live_flow_disables_without_fixture(self):
        self.assertEqual(self.call("advance"), {"status": "bot_flow_not_configured"})

    def test_assigns_only_ready_items_using_integer_kopecks(self):
        (self.case / "categories.json").write_text(json.dumps({"medical": ["pharmacy"]}))
        receipt = {"status": "ready", "operation": "purchase", "items": [
            {"id": "r1-1", "amount_kopecks": 12990},
            {"id": "r1-2", "amount_kopecks": 10},
        ]}
        with patch.object(self.broker, "receipts", return_value={"receipts": [receipt]}):
            with self.assertRaises(ValueError):
                self.call("assign", assignments={"r1-1": ["medical", "pharmacy"]})
            self.assertEqual(
                self.broker.assign(self.case, {
                    "r1-1": ["medical", "pharmacy"], "r1-2": ["medical", "pharmacy"],
                }),
                {"medical": {"pharmacy": 13000}},
            )
