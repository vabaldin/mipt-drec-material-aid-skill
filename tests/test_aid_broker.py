import json
from pathlib import Path
import sqlite3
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

    def test_status_closes_database_connection(self):
        connection = sqlite3.connect(self.case / "state.sqlite3")
        self.addCleanup(connection.close)
        with patch("aid.sqlite3.connect", return_value=connection):
            self.assertEqual(self.call("status"), {"status": "draft"})
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")

    def test_rejects_malformed_category_map(self):
        (self.case / "categories.json").write_text(json.dumps({"medical": "pharmacy"}))
        receipt = {"status": "ready", "operation": "purchase", "items": [
            {"id": "r1-1", "amount_kopecks": 12990},
        ]}
        with patch.object(self.broker, "receipts", return_value={"receipts": [receipt]}):
            with self.assertRaisesRegex(ValueError, "Invalid category map"):
                self.call("assign", assignments={"r1-1": ["medical", "harm"]})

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


class RestartTests(unittest.TestCase):
    def test_restart_recovers_orphan_and_terminates_cleanly(self):
        import os
        import socket
        import subprocess
        import time

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "broker.sock"
            cases = root / "cases"
            cases.mkdir(mode=0o700)
            with socket.socket(socket.AF_UNIX) as orphan:
                orphan.bind(str(path))
            process = subprocess.Popen([
                sys.executable, "-B", str(Path(sys.path[0]) / "aid.py"),
                "--socket", str(path), "serve", "--cases", str(cases),
                "--socket-gid", str(os.getgid()),
            ])
            try:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        with socket.socket(socket.AF_UNIX) as client:
                            client.connect(str(path))
                            client.sendall(b"{}\n")
                            self.assertIn(b"request_failed", client.recv(1024))
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        if process.poll() is not None or time.monotonic() > deadline:
                            self.fail("broker did not replace the orphan socket")
                        time.sleep(0.01)
            finally:
                process.terminate()
                process.wait(timeout=5)
            self.assertEqual(process.returncode, 0)
            self.assertFalse(path.exists())
