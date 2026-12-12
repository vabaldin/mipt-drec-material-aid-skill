"""Unix-socket broker and redacted client for a private material-aid workflow."""
import argparse
from contextlib import closing
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import socketserver
import sqlite3
import stat
import subprocess
import sys

CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
LIMIT = 1024 * 1024
SCRIPTS = Path(__file__).resolve().parent
STEPS = {
    "draft": ("category_prompt", "categories_entered"),
    "categories_entered": ("supporting_documents_prompt", "waiting_first_confirmation"),
    "waiting_first_confirmation": ("first_confirmed", "waiting_form"),
    "waiting_form": ("generated_form", "waiting_scan"),
    "waiting_scan": ("upload_prompt", "waiting_final_confirmation"),
    "waiting_final_confirmation": ("final_confirmed", "waiting_ack"),
    "waiting_ack": ("acknowledged", "submitted"),
}


class Broker:
    def __init__(self, cases: Path):
        self.cases = cases.resolve(strict=True)
        for directory in (self.cases,):
            if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
                raise ValueError("Case storage must be private")

    def __call__(self, request):
        if not isinstance(request, dict):
            raise ValueError
        case_id = request.get("case_id")
        if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id):
            raise ValueError
        case = self.cases / case_id
        if not case.is_dir() or case.is_symlink() or case.stat().st_mode & 0o077:
            raise ValueError
        operation = request.get("operation")
        expected_keys = {"operation", "case_id"}
        if operation == "assign":
            expected_keys.add("assignments")
        if request.keys() != expected_keys:
            raise ValueError
        with closing(sqlite3.connect(case / "state.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            if operation == "receipts":
                return self.receipt_snapshot(case, db, establish=True)
            if operation == "assign":
                if self.get(db, "status", "draft") != "draft":
                    raise ValueError
                receipts = self.receipt_snapshot(case, db, establish=False)
                totals = self.assign(case, request["assignments"], receipts)
                self.put(db, "totals", totals)
                return {"status": "assigned"}
            if operation == "status":
                return {"status": self.get(db, "status", "draft")}
            if operation == "advance":
                return {"status": self.advance(case, db)}
        raise ValueError

    @staticmethod
    def get(db, key, default):
        row = db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def put(db, key, value):
        db.execute(
            "INSERT INTO state VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    @staticmethod
    def receipts(case):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "receipt_ocr.py"), str(case / "receipts.pdf")],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=180,
            env={key: value for key, value in os.environ.items()
                 if key in {"PATH", "LANG", "LC_ALL", "TESSDATA_PREFIX"}},
        )
        data = json.loads(result.stdout)
        if data["schema_version"] != 1 or data["currency"] != "RUB":
            raise ValueError
        # Independently restrict what may cross the broker boundary.
        clean_receipts = []
        for receipt in data["receipts"]:
            clean = {key: receipt[key] for key in
                     ("id", "date", "operation", "total_kopecks", "total_source", "status", "issues")}
            clean["items"] = [{key: item[key] for key in ("id", "name", "amount_kopecks")}
                              for item in receipt["items"]]
            clean_receipts.append(clean)
        return {"schema_version": 1, "currency": "RUB", "receipts": clean_receipts}

    def receipt_snapshot(self, case, db, *, establish):
        expected = self.get(db, "receipt_fingerprint", None)
        if expected is None and not establish:
            raise ValueError("Review receipts before assigning items")
        receipts = self.receipts(case)
        serialized = json.dumps(receipts, sort_keys=True, separators=(",", ":"))
        fingerprint = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        if expected is None:
            db.execute(
                "INSERT INTO state VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
                ("receipt_fingerprint", json.dumps(fingerprint)),
            )
            expected = self.get(db, "receipt_fingerprint", None)
        if expected != fingerprint:
            raise ValueError("Receipt data changed after review")
        return receipts

    def assign(self, case, assignments, receipts):
        categories = json.loads((case / "categories.json").read_text())
        if not isinstance(categories, dict) or any(
            not isinstance(subcategories, list)
            or not all(isinstance(subcategory, str) for subcategory in subcategories)
            for subcategories in categories.values()
        ):
            raise ValueError("Invalid category map")
        if not isinstance(assignments, dict):
            raise ValueError
        items = {}
        for receipt in receipts["receipts"]:
            if receipt["status"] != "ready" or receipt["operation"] != "purchase":
                raise ValueError
            for item in receipt["items"]:
                if item["id"] in items or type(item["amount_kopecks"]) is not int:
                    raise ValueError
                items[item["id"]] = item["amount_kopecks"]
        if not items or assignments.keys() != items.keys():
            raise ValueError
        totals = {}
        for item, pair in assignments.items():
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(s, str) for s in pair):
                raise ValueError
            category, subcategory = pair
            if subcategory not in categories.get(category, []):
                raise ValueError
            group = totals.setdefault(category, {})
            group[subcategory] = group.get(subcategory, 0) + items[item]
        return totals

    def advance(self, case, db):
        """Consume one expected event from an operator-owned synthetic fixture."""
        fixture = case / "simulation.json"
        if not fixture.is_file():
            return "bot_flow_not_configured"
        simulation = json.loads(fixture.read_text())
        status = self.get(db, "status", "draft")
        if status == "submitted":
            return status
        cursor = self.get(db, "cursor", 0)
        events = simulation["events"]
        if cursor >= len(events):
            return status
        event, next_status = STEPS[status]
        if events[cursor] != event:
            return "bot_flow_needs_review"
        if status == "draft" and not self.get(db, "totals", {}):
            return "waiting_category_assignments"
        if status == "categories_entered":
            if not (case / "income-certificate.pdf").is_file() or not (case / "screenshot.png").is_file():
                return "waiting_supporting_documents"
        if status == "waiting_form":
            from aid_print import prepare

            prepare(case / "print", case / "fixture-form.docx", simulation["phone_marker"])
        if status == "waiting_scan":
            if simulation.get("separate_final_confirmation") is not True:
                return "manual_handoff_required"
            from aid_print import signed_scan

            if signed_scan(case / "print") is None:
                return status
        self.put(db, "status", next_status)
        self.put(db, "cursor", cursor + 1)
        return next_status


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            line = self.rfile.readline(LIMIT + 1)
            if len(line) > LIMIT:
                raise ValueError
            result = self.server.broker(json.loads(line))
            response = {"ok": True, "result": result}
        except Exception:
            # Paths, document bytes and exceptions are private.
            response = {"ok": False, "error": "request_failed"}
        self.wfile.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")


def serve(socket_path, cases, socket_gid):
    parent = socket_path.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise ValueError("Socket parent must be service-owned and protected")
    broker = Broker(cases)
    lock_path = socket_path.with_name(socket_path.name + ".lock")
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        remove_orphan(socket_path)
        with socketserver.UnixStreamServer(str(socket_path), Handler, bind_and_activate=False) as server:
            server.broker = broker
            server.server_bind()
            inode = socket_path.stat()
            try:
                os.chown(socket_path, -1, socket_gid)
                os.chmod(socket_path, 0o660)
                server.server_activate()
                server.serve_forever()
            finally:
                if socket_path.exists() and os.path.samestat(inode, socket_path.stat()):
                    socket_path.unlink()


def remove_orphan(socket_path):
    try:
        info = socket_path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Existing socket path is not a service-owned socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(socket_path))
        except OSError as error:
            if error.errno != errno.ECONNREFUSED:
                raise
        else:
            raise ValueError("A service is already listening on the socket")
    if os.path.samestat(info, socket_path.lstat()):
        socket_path.unlink()


def terminate(_signal, _frame):
    raise SystemExit(0)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--socket", type=Path, default=Path(os.environ.get("AID_SOCKET", "/run/aid/aid.sock")))
    commands = parser.add_subparsers(dest="command", required=True)
    service = commands.add_parser("serve")
    service.add_argument("--cases", required=True, type=Path)
    service.add_argument("--socket-gid", required=True, type=int)
    commands.add_parser("receipts").add_argument("case_id")
    assignment = commands.add_parser("assign")
    assignment.add_argument("case_id")
    bot = commands.add_parser("bot")
    bot.add_argument("action", choices=["advance", "status"])
    bot.add_argument("case_id")
    args = parser.parse_args()
    if args.command == "serve":
        os.umask(0o077)
        signal.signal(signal.SIGTERM, terminate)
        serve(args.socket, args.cases, args.socket_gid)
        return
    request = {"operation": args.action if args.command == "bot" else args.command,
               "case_id": args.case_id}
    if args.command == "assign":
        request["assignments"] = json.loads(sys.stdin.read(LIMIT + 1))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(str(args.socket))
        client.sendall(json.dumps(request).encode() + b"\n")
        with client.makefile("rb") as stream:
            response = json.loads(stream.readline())
    print(json.dumps(response.get("result", response), ensure_ascii=False))
    if not response["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
