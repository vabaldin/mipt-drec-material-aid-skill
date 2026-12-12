from dataclasses import dataclass
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from scripts.aid_telegram import PinnedBot


@dataclass
class Peer:
    user_id: int


@dataclass
class CallbackButton:
    text: str
    data: bytes
    requires_password: bool = False


class TelegramWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = PinnedBot.__new__(PinnedBot)
        self.bot._PinnedBot__peer = Peer(42)
        self.bot._PinnedBot__types = SimpleNamespace(
            PeerUser=Peer, KeyboardButton=type("ReplyButton", (), {}),
            KeyboardButtonCallback=CallbackButton, Document=SimpleNamespace,
            InputDocumentFileLocation=SimpleNamespace,
        )
        self.history = AsyncMock()
        self.bot.history = self.history
        self.request = AsyncMock()
        self.bot._PinnedBot__request = self.request
        self.bot._PinnedBot__functions = SimpleNamespace(messages=SimpleNamespace(
            GetBotCallbackAnswerRequest=SimpleNamespace,
        ))

    def message(self, **overrides):
        fields = {"id": 11, "peer_id": Peer(42), "from_id": Peer(42), "out": False}
        return SimpleNamespace(**(fields | overrides))

    async def test_click_targets_callback_on_expected_bot_message(self):
        markup = SimpleNamespace(rows=[SimpleNamespace(buttons=[CallbackButton("Next", b"step")])])
        self.history.return_value = [
            self.message(out=True), self.message(from_id=Peer(9)),
            self.message(id=10), self.message(reply_markup=markup),
        ]
        await self.bot.click(11, "Next")
        self.history.assert_awaited_once_with(offset_id=12)
        self.request.assert_awaited_once_with(SimpleNamespace(peer=Peer(42), msg_id=11, data=b"step"))

    async def test_click_rejects_duplicate_labels_and_password_callbacks(self):
        for buttons in [
            [CallbackButton("Next", b"one"), CallbackButton("Next", b"two")],
            [CallbackButton("Next", b"one", requires_password=True)],
        ]:
            with self.subTest(buttons=buttons):
                markup = SimpleNamespace(rows=[SimpleNamespace(buttons=buttons)])
                self.history.return_value = [self.message(reply_markup=markup)]
                with self.assertRaises(ValueError):
                    await self.bot.click(11, "Next")
        self.request.assert_not_awaited()

    def fake_download(self, payload):
        document = SimpleNamespace(
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            size=4, id=1, access_hash=2, file_reference=b"ref", dc_id=3,
        )
        self.history.return_value = [self.message(media=SimpleNamespace(document=document))]

        async def iter_download(location, *, file_size, dc_id):
            self.assertEqual(
                location,
                SimpleNamespace(id=1, access_hash=2, file_reference=b"ref", thumb_size=""),
            )
            self.assertEqual((file_size, dc_id), (4, 3))
            yield payload[:2]
            yield payload[2:]

        self.bot._PinnedBot__client = SimpleNamespace(iter_download=iter_download)

    async def test_download_writes_exact_size_and_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "form.docx"
            self.fake_download(b"abcd")
            await self.bot.download_docx(11, output)
            self.assertEqual(output.read_bytes(), b"abcd")
            self.fake_download(b"wxyz")
            with self.assertRaises(FileExistsError):
                await self.bot.download_docx(11, output)
            self.assertEqual(output.read_bytes(), b"abcd")

    async def test_download_checks_size_and_cleans_up_incomplete_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "form.docx"
            for payload, error in [(b"abc", "Incomplete"), (b"abcde", "size mismatch")]:
                with self.subTest(payload=payload):
                    self.fake_download(payload)
                    with self.assertRaisesRegex(ValueError, error):
                        await self.bot.download_docx(11, output)
                    self.assertFalse(output.exists())
