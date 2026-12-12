import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import aid, aid_print


class BrokerWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.case = root / "example"
        self.case.mkdir(mode=0o700)
        self.broker = aid.Broker(root)

    def call(self, operation, **extra):
        return self.broker({"operation": operation, "case_id": "example", **extra})

    def test_receipt_response_exposes_only_workflow_fields(self):
        receipt = {
            "id": "r1", "date": "2025-01-02", "operation": "purchase",
            "total_kopecks": 150, "total_source": "fiscal_qr", "status": "ready",
            "issues": [], "items": [{"id": "r1-1", "name": "Tea", "amount_kopecks": 150}],
        }
        expected = {"schema_version": 1, "currency": "RUB", "receipts": [receipt]}
        raw = {**expected, "debug": "internal", "receipts": [{
            **receipt, "fiscal_identity": "internal",
            "items": [{**receipt["items"][0], "raw_text": "internal"}],
        }]}
        with patch.object(aid.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(raw).encode()
            self.assertEqual(self.call("receipts"), expected)

    def test_receipt_response_rejects_unsupported_versions_and_currencies(self):
        for version, currency in [(2, "RUB"), (1, "USD")]:
            with self.subTest(version=version, currency=currency):
                data = {"schema_version": version, "currency": currency, "receipts": []}
                with patch.object(aid.subprocess, "run") as run:
                    run.return_value.stdout = json.dumps(data).encode()
                    with self.assertRaises(ValueError):
                        self.call("receipts")

    def test_unexpected_event_keeps_case_at_current_step(self):
        fixture = self.case / "simulation.json"
        fixture.write_text(json.dumps({"events": ["acknowledged"]}))
        self.assertEqual(self.call("advance"), {"status": "bot_flow_needs_review"})
        self.assertEqual(self.call("status"), {"status": "draft"})
        fixture.write_text(json.dumps({"events": ["category_prompt"]}))
        self.assertEqual(self.call("advance"), {"status": "waiting_category_assignments"})

    def test_simulation_waits_for_documents_scan_and_acknowledgment(self):
        fixture = self.case / "simulation.json"
        events = [
            "category_prompt", "supporting_documents_prompt", "first_confirmed",
            "generated_form", "upload_prompt", "final_confirmed", "acknowledged",
        ]
        simulation = {"events": events, "phone_marker": "[PHONE]"}
        fixture.write_text(json.dumps(simulation))
        (self.case / "categories.json").write_text(json.dumps({"study": ["books"]}))
        extracted = {"receipts": [{"status": "ready", "operation": "purchase", "items": [
            {"id": "r1-1", "amount_kopecks": 150},
        ]}]}
        with patch.object(self.broker, "receipts", return_value=extracted):
            self.assertEqual(self.call("receipts"), extracted)
            self.assertEqual(
                self.call("assign", assignments={"r1-1": ["study", "books"]}),
                {"status": "assigned"},
            )

        self.assertEqual(self.call("advance"), {"status": "categories_entered"})
        self.assertEqual(self.call("advance"), {"status": "waiting_supporting_documents"})
        (self.case / "income-certificate.pdf").touch()
        self.assertEqual(self.call("advance"), {"status": "waiting_supporting_documents"})
        (self.case / "screenshot.png").touch()
        self.assertEqual(self.call("advance"), {"status": "waiting_first_confirmation"})
        self.assertEqual(self.call("advance"), {"status": "waiting_form"})
        with patch.dict("sys.modules", {"aid_print": aid_print}):
            with patch.object(aid_print, "prepare") as prepare:
                self.assertEqual(self.call("advance"), {"status": "waiting_scan"})
                prepare.assert_called_once_with(
                    self.case / "print", self.case / "fixture-form.docx", "[PHONE]",
                )
            with patch.object(aid_print, "signed_scan", return_value=None) as signed_scan:
                self.assertEqual(self.call("advance"), {"status": "manual_handoff_required"})
                signed_scan.assert_not_called()
                simulation["separate_final_confirmation"] = True
                fixture.write_text(json.dumps(simulation))
                self.assertEqual(self.call("advance"), {"status": "waiting_scan"})
                signed_scan.return_value = self.case / "signed-scan.pdf"
                self.assertEqual(self.call("advance"), {"status": "waiting_final_confirmation"})
        self.assertEqual(self.call("advance"), {"status": "waiting_ack"})
        self.assertEqual(self.call("advance"), {"status": "submitted"})
        self.assertEqual(self.call("advance"), {"status": "submitted"})
