"""Private preparation, approval, and signed-file registration."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid


@contextlib.contextmanager
def locked(job_dir, *, blocking=True):
    job_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = job_dir.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise ValueError("Print job directory must be private")
    with (job_dir / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def state(job_dir):
    path = job_dir / "print-state.json"
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(job_dir, values):
    with tempfile.NamedTemporaryFile(mode="w", dir=job_dir, delete=False) as handle:
        path = Path(handle.name)
        try:
            json.dump(values, handle)
            handle.flush()
            path.replace(job_dir / "print-state.json")
        finally:
            path.unlink(missing_ok=True)


def fill_phone(source, destination, marker, phone):
    from docx import Document
    from docx.text.paragraph import Paragraph

    if not marker or not re.fullmatch(r"[+0-9 ()-]{7,30}", phone) or not re.search(r"\d{7}", re.sub(r"\D", "", phone)):
        raise ValueError("Invalid phone field configuration")
    document = Document(source)
    parts = [document.part]
    from docx.parts.hdrftr import FooterPart, HeaderPart
    parts.extend(part for part in document.part.package.parts if isinstance(part, (HeaderPart, FooterPart)))
    matches = []
    for part in parts:
        for element in part.element.xpath(".//w:p"):
            paragraph = Paragraph(element, document)
            visible = "".join(element.xpath("./*/descendant-or-self::w:t/text()"))
            runs = paragraph.runs
            plain = "".join(run.text for run in runs)
            if visible != plain and (marker in visible or marker in plain):
                raise ValueError("Unsupported phone field structure")
            start = plain.find(marker)
            while start >= 0:
                matches.append((runs, start))
                start = plain.find(marker, start + 1)
    if len(matches) != 1:
        raise ValueError("Expected exactly one phone field")
    runs, start = matches[0]
    end = start + len(marker)
    offset = 0
    for run in runs:
        content = run.text
        next_offset = offset + len(content)
        if offset < end and start < next_offset:
            if len(run._element.xpath("./w:t")) != 1 or run._element.xpath("./*[not(self::w:rPr or self::w:t)]"):
                raise ValueError("Unsupported phone field run")
            left = max(0, start - offset)
            right = min(len(content), end - offset)
            replacement = phone if offset <= start else ""
            run.text = content[:left] + replacement + content[right:]
        offset = next_offset
    document.save(destination)


def prepare(job_dir: Path, source: Path, marker: str) -> str:
    job_dir = job_dir.absolute()
    phone = os.environ.get("AID_CONTACT_PHONE", "")
    with locked(job_dir):
        revision = uuid.uuid4().hex
        with tempfile.TemporaryDirectory(dir=job_dir) as temporary:
            work = Path(temporary)
            docx = work / "application.docx"
            fill_phone(source, docx, marker, phone)
            subprocess.run(
                [os.environ.get("AID_SOFFICE", "soffice"),
                 f"-env:UserInstallation={(work / 'profile').as_uri()}",
                 "--headless", "--convert-to", "pdf:writer_pdf_Export",
                 "--outdir", str(work), str(docx)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=True, timeout=120,
                env={key: value for key, value in os.environ.items() if key != "AID_CONTACT_PHONE"},
            )
            validate_pdf(work / "application.pdf")
            target = job_dir / revision
            target.mkdir(mode=0o700)
            docx.replace(target / "application.docx")
            (work / "application.pdf").replace(target / "application.pdf")
        save_state(job_dir, {"revision": revision, "printed": False})
        return revision


def validate_pdf(path):
    if path.suffix.lower() != ".pdf":
        raise ValueError("Expected a PDF")
    import pypdfium2 as pdfium

    with pdfium.PdfDocument(path) as document:
        if not len(document):
            raise ValueError("Expected at least one PDF page")
        for page in document:
            try:
                page.get_size()
            finally:
                page.close()


def print_job(job_dir):
    with locked(job_dir):
        current = state(job_dir)
        revision = current.get("revision")
        if not revision:
            raise ValueError("No current print job")
        path = job_dir / revision / "application.pdf"
        base = Path(__file__).resolve().parent
        if sys.platform == "darwin":
            command = ["/usr/bin/swift", str(base / "aid_print_macos.swift"), str(path)]
        elif sys.platform.startswith("linux"):
            if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                return False
            command = [sys.executable, str(base / "aid_print_linux.py"), str(path)]
        else:
            return False
        result = subprocess.run(command, check=False)
        if result.returncode:
            return False
        current["printed"] = True
        save_state(job_dir, current)
    return True


def register_scan(job_dir, scan, revision):
    with locked(job_dir):
        current = state(job_dir)
        if current.get("revision") != revision or not current.get("printed"):
            raise ValueError("Print approval is required for the current form revision")
        target = job_dir / revision / "signed-scan.pdf"
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".pdf", delete=False) as handle:
            path = Path(handle.name)
            try:
                with scan.open("rb") as source:
                    shutil.copyfileobj(source, handle)
                handle.flush()
                validate_pdf(path)
                path.replace(target)
            finally:
                path.unlink(missing_ok=True)


def signed_scan(job_dir: Path) -> Path | None:
    try:
        with locked(job_dir, blocking=False):
            current = state(job_dir)
            if not current.get("printed"):
                return None
            path = job_dir / current["revision"] / "signed-scan.pdf"
            return path if path.is_file() else None
    except BlockingIOError:
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "print", "register"))
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("--scan", type=Path)
    parser.add_argument("--revision")
    args = parser.parse_args()
    job = args.job_dir.resolve()
    try:
        if args.action == "status":
            with locked(job):
                current = state(job)
                print(json.dumps(current))
        elif args.action == "print":
            if not print_job(job):
                print("Print remains pending", file=sys.stderr)
                return 1
        else:
            if not args.scan or not args.revision:
                parser.error("register requires --scan and --revision")
            register_scan(job, args.scan, args.revision)
    except Exception:
        print("Private print operation failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
