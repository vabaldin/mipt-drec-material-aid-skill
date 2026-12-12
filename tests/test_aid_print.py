from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import aid_print


class PrintTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.job = self.directory / "job"
        self.job.mkdir(mode=0o700)

    @unittest.skipUnless(find_spec("docx"), "python-docx is unavailable")
    def test_fill_phone_across_formatted_runs(self):
        from docx import Document

        document = Document()
        paragraph = document.add_paragraph()
        paragraph.add_run("Phone: ")
        paragraph.add_run("[[PH").bold = True
        paragraph.add_run("ONE]] (contact)").italic = True
        input_file = self.directory / "in.docx"
        output_file = self.directory / "out.docx"
        document.save(input_file)

        aid_print.fill_phone(input_file, output_file, "[[PHONE]]", "+70000000000")
        result = Document(output_file).paragraphs[0]
        self.assertEqual(result.text, "Phone: +70000000000 (contact)")
        self.assertTrue(result.runs[1].bold)
        self.assertTrue(result.runs[2].italic)

    @unittest.skipUnless(find_spec("docx"), "python-docx is unavailable")
    def test_duplicate_marker_stops_before_writing(self):
        from docx import Document

        document = Document()
        document.add_paragraph("[PHONE] [PHONE]")
        input_file = self.directory / "in.docx"
        output_file = self.directory / "out.docx"
        document.save(input_file)
        with self.assertRaises(ValueError):
            aid_print.fill_phone(input_file, output_file, "[PHONE]", "+70000000000")
        self.assertFalse(output_file.exists())

    @unittest.skipUnless(find_spec("docx"), "python-docx is unavailable")
    def test_hyperlink_text_prevents_a_false_marker_across_runs(self):
        from docx import Document
        from docx.oxml import OxmlElement

        document = Document()
        paragraph = document.add_paragraph()
        paragraph.add_run("[[PH")
        link = OxmlElement("w:hyperlink")
        run = OxmlElement("w:r")
        text = OxmlElement("w:t")
        text.text = "intervening text"
        run.append(text)
        link.append(run)
        paragraph._p.append(link)
        paragraph.add_run("ONE]]")
        input_file = self.directory / "in.docx"
        output_file = self.directory / "out.docx"
        document.save(input_file)

        with self.assertRaisesRegex(ValueError, "Unsupported phone field structure"):
            aid_print.fill_phone(input_file, output_file, "[[PHONE]]", "+70000000000")
        self.assertFalse(output_file.exists())

    def test_signed_scan_requires_approved_current_revision(self):
        scan = self.directory / "scan.pdf"
        scan.write_bytes(b"synthetic pdf")
        revision = "first"
        (self.job / revision).mkdir(mode=0o700)
        aid_print.save_state(self.job, {"revision": revision, "printed": False})
        self.assertIsNone(aid_print.signed_scan(self.job))
        with self.assertRaises(ValueError):
            aid_print.register_scan(self.job, scan, revision)

        aid_print.save_state(self.job, {"revision": revision, "printed": True})
        with patch.object(aid_print, "validate_pdf"):
            aid_print.register_scan(self.job, scan, revision)
        self.assertEqual(aid_print.signed_scan(self.job).read_bytes(), b"synthetic pdf")

        aid_print.save_state(self.job, {"revision": "next", "printed": True})
        self.assertIsNone(aid_print.signed_scan(self.job))
        with self.assertRaises(ValueError):
            aid_print.register_scan(self.job, scan, revision)

    def test_dialog_cancellation_does_not_authorize_registration(self):
        aid_print.save_state(self.job, {"revision": "first", "printed": False})
        with patch.object(aid_print.sys, "platform", "darwin"):
            with patch.object(aid_print.subprocess, "run") as run:
                run.return_value.returncode = 1
                self.assertFalse(aid_print.print_job(self.job))
                self.assertFalse(aid_print.state(self.job)["printed"])
                run.return_value.returncode = 0
                self.assertTrue(aid_print.print_job(self.job))
                self.assertTrue(aid_print.state(self.job)["printed"])
