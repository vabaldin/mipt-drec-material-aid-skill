"""Private Telegram adapter. The broker ships with a simulated flow only."""

import asyncio
from pathlib import Path


class PinnedBot:
    def __init__(self, *, session, api_id, api_hash, bot_id, access_hash):
        from telethon import TelegramClient, functions, types

        if type(bot_id) is not int or bot_id < 1:
            raise ValueError("Invalid pinned bot ID")
        if type(access_hash) is not int or not -(2**63) <= access_hash < 2**63:
            raise ValueError("Invalid pinned bot access hash")
        self.__client = TelegramClient(
            session, api_id, api_hash, receive_updates=False, catch_up=False,
            request_retries=0, flood_sleep_threshold=0,
        )
        self.__peer = types.InputPeerUser(bot_id, access_hash)
        self.__functions = functions
        self.__types = types

    async def connect(self):
        await self.__client.connect()

    async def close(self):
        await self.__client.disconnect()

    async def __request(self, request):
        messages = self.__functions.messages
        allowed = (
            messages.GetHistoryRequest, messages.SendMessageRequest,
            messages.GetBotCallbackAnswerRequest, messages.SendMediaRequest,
        )
        if type(request) not in allowed or request.peer != self.__peer:
            raise ValueError("Telegram request is outside the configured chat")
        return await self.__client(request)

    async def history(self, *, offset_id=0):
        response = await self.__request(self.__functions.messages.GetHistoryRequest(
            peer=self.__peer, offset_id=offset_id, offset_date=None,
            add_offset=0, limit=100, max_id=0, min_id=0, hash=0,
        ))
        return [
            message for message in response.messages
            if type(getattr(message, "peer_id", None)) is self.__types.PeerUser
            and message.peer_id.user_id == self.__peer.user_id
        ]

    async def __bot_message(self, message_id):
        # getHistory offset is exclusive. Never use global getMessages.
        messages = await self.history(offset_id=message_id + 1)
        for message in messages:
            sender = message.from_id or message.peer_id
            if (message.id == message_id and not message.out
                    and type(sender) is self.__types.PeerUser
                    and sender.user_id == self.__peer.user_id):
                return message
        raise ValueError("Expected bot message unavailable")

    async def send_text(self, text, *, random_id):
        return await self.__request(self.__functions.messages.SendMessageRequest(
            peer=self.__peer, message=text, random_id=random_id, no_webpage=True,
        ))

    async def click(self, message_id, label):
        message = await self.__bot_message(message_id)
        rows = getattr(message.reply_markup, "rows", ())
        buttons = [button for row in rows for button in row.buttons if button.text == label]
        if len(buttons) != 1:
            raise ValueError("Expected an unambiguous button")
        button = buttons[0]
        if type(button) is self.__types.KeyboardButton:
            raise ValueError("Reply buttons require a separately checkpointed send")
        if type(button) is not self.__types.KeyboardButtonCallback or button.requires_password:
            raise ValueError("Unsupported button type")
        return await self.__request(
            self.__functions.messages.GetBotCallbackAnswerRequest(
                peer=self.__peer, msg_id=message.id, data=button.data,
            )
        )

    async def send_document(self, path: Path, *, random_id, mime_type):
        uploaded = await self.__client.upload_file(path)
        media = self.__types.InputMediaUploadedDocument(
            file=uploaded, mime_type=mime_type,
            attributes=[self.__types.DocumentAttributeFilename(path.name)],
            force_file=True,
        )
        return await self.__request(self.__functions.messages.SendMediaRequest(
            peer=self.__peer, media=media, message="", random_id=random_id,
        ))

    async def download_docx(self, message_id, destination):
        message = await self.__bot_message(message_id)
        media = getattr(message, "media", None)
        document = getattr(media, "document", None)
        if (type(document) is not self.__types.Document
                or document.mime_type !=
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                or not 0 < document.size <= 16 * 1024 * 1024):
            raise ValueError("Expected a bounded DOCX attachment")
        location = self.__types.InputDocumentFileLocation(
            id=document.id, access_hash=document.access_hash,
            file_reference=document.file_reference, thumb_size="",
        )
        # Passing the file location rather than a Message prevents Telethon
        # from attempting a refresh via a global message-ID lookup.
        output = destination.open("xb")
        try:
            with output:
                received = 0
                async for chunk in self.__client.iter_download(
                    location, file_size=document.size, dc_id=document.dc_id,
                ):
                    received += len(chunk)
                    if received > document.size:
                        raise ValueError("Attachment size mismatch")
                    output.write(chunk)
                if received != document.size:
                    raise ValueError("Incomplete attachment")
        except (Exception, asyncio.CancelledError):
            # The caller provides a fresh path in private case storage.
            destination.unlink(missing_ok=True)
            raise
