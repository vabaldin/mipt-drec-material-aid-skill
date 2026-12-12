import asyncio
from dataclasses import dataclass
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aid_telegram import PinnedBot


@dataclass
class Peer:
    user_id: int


@dataclass
class Send:
    peer: Peer
    message: str
    random_id: int
    no_webpage: bool


class PinTests(unittest.TestCase):
    def test_transport_boundary_checks_request_type_and_exact_destination(self):
        requests = []

        async def transport(request):
            requests.append(request)

        bot = PinnedBot.__new__(PinnedBot)
        bot._PinnedBot__peer = Peer(42)
        bot._PinnedBot__client = transport
        bot._PinnedBot__functions = SimpleNamespace(messages=SimpleNamespace(
            GetHistoryRequest=type("History", (), {}),
            SendMessageRequest=Send,
            GetBotCallbackAnswerRequest=type("Callback", (), {}),
            SendMediaRequest=type("Media", (), {}),
        ))

        asyncio.run(bot.send_text("100.00", random_id=1))
        self.assertEqual(requests, [Send(Peer(42), "100.00", 1, True)])
        with self.assertRaises(ValueError):
            asyncio.run(bot._PinnedBot__request(Send(Peer(9), "100.00", 2, True)))
        with self.assertRaises(ValueError):
            asyncio.run(bot._PinnedBot__request(SimpleNamespace(peer=Peer(42))))
        self.assertEqual(len(requests), 1)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_download_removes_partial_output(self):
        bot = PinnedBot.__new__(PinnedBot)
        bot._PinnedBot__types = SimpleNamespace(
            Document=SimpleNamespace, InputDocumentFileLocation=SimpleNamespace,
        )
        document = SimpleNamespace(
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size=4, id=1, access_hash=2, file_reference=b"ref", dc_id=3,
        )

        async def message(_id):
            return SimpleNamespace(media=SimpleNamespace(document=document))

        started = asyncio.Event()
        resume = asyncio.Event()

        async def download(*_args, **_kwargs):
            yield b"ab"
            started.set()
            await resume.wait()
            yield b"cd"

        bot._PinnedBot__bot_message = message
        bot._PinnedBot__client = SimpleNamespace(iter_download=download)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "form.docx"
            task = asyncio.create_task(bot.download_docx(11, output))
            try:
                await asyncio.wait_for(started.wait(), timeout=1)
            finally:
                task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(output.exists())
            resume.set()
            await bot.download_docx(11, output)
            self.assertEqual(output.read_bytes(), b"abcd")
