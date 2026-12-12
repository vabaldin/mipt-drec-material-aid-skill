from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import aid_print


class PrintWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.job = self.directory / "job"
        self.job.mkdir(mode=0o700)
        self.revision = self.job / "current"
        self.revision.mkdir()
        aid_print.save_state(self.job, {"revision": "current", "printed": True})

    def test_failed_conversion_keeps_approved_revision(self):
        source = self.directory / "form.docx"

        def fill_phone(source_path, destination, marker, phone):
            self.assertEqual((source_path, marker, phone), (source, "[PHONE]", "+70000000000"))
            destination.write_bytes(b"form")

        error = subprocess.CalledProcessError(1, ["soffice"])
        with (
            patch.dict("os.environ", {"AID_CONTACT_PHONE": "+70000000000"}),
            patch.object(aid_print, "fill_phone", side_effect=fill_phone),
            patch.object(aid_print.subprocess, "run", side_effect=error) as convert,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                aid_print.prepare(self.job, source, "[PHONE]")
        self.assertNotIn("AID_CONTACT_PHONE", convert.call_args.kwargs["env"])
        self.assertEqual(aid_print.state(self.job), {"revision": "current", "printed": True})
        self.assertEqual(
            [path for path in self.job.iterdir() if path.is_dir()], [self.revision],
        )

    def test_invalid_replacement_scan_keeps_previous_scan(self):
        signed = self.revision / "signed-scan.pdf"
        signed.write_bytes(b"previous")
        rejected = self.directory / "replacement.pdf"
        rejected.write_bytes(b"invalid")
        with patch.object(aid_print, "validate_pdf", side_effect=ValueError("Invalid PDF")):
            with self.assertRaisesRegex(ValueError, "Invalid PDF"):
                aid_print.register_scan(self.job, rejected, "current")
        self.assertEqual(signed.read_bytes(), b"previous")
        self.assertEqual(list(self.revision.iterdir()), [signed])

    def test_busy_job_defers_scan_lookup(self):
        signed = self.revision / "signed-scan.pdf"
        signed.touch()
        with aid_print.locked(self.job):
            self.assertIsNone(aid_print.signed_scan(self.job))
        self.assertEqual(aid_print.signed_scan(self.job), signed)

    def test_headless_linux_does_not_invoke_print_helper(self):
        aid_print.save_state(self.job, {"revision": "current", "printed": False})
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(aid_print.sys, "platform", "linux"),
            patch.object(aid_print.subprocess, "run") as run,
        ):
            self.assertFalse(aid_print.print_job(self.job))
            run.assert_not_called()
        self.assertFalse(aid_print.state(self.job)["printed"])
