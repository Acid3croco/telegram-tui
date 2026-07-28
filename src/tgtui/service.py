"""Telethon service layer.

Owns the MTProto client and translates between Telethon objects and the plain
models the UI consumes. Everything runs on the single shared asyncio loop that
Textual owns — the client is connected with `await connect()` (never
`run_until_disconnected()`), and update handlers do nothing but hand a plain
model to a callback.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import platform
from dataclasses import replace
from collections.abc import Callable

from telethon import TelegramClient, events, utils
from telethon.tl import types as tl

from . import __version__
from .models import ChatItem, MessageItem, PeerStatus
from .paths import secure_session_file, session_file

# Short flood-waits are slept through transparently by Telethon; anything
# longer surfaces as FloodWaitError so the UI can show a countdown instead of
# silently freezing.
FLOOD_SLEEP_THRESHOLD = 15

# Telethon's connect()/RPCs have no timeout of their own: a wedged init
# request would otherwise hang "Connecting…" forever with no feedback.
CONNECT_TIMEOUT = 40
RPC_TIMEOUT = 20

log = logging.getLogger(__name__)


class AlreadyRunningError(Exception):
    """Another tgtui process holds the session lock."""


class TelegramService:
    def __init__(self) -> None:
        self.client: TelegramClient | None = None
        self._creds: tuple[int, str] | None = None
        self._phone: str | None = None
        self._code_hash: str | None = None
        self._lock_fd = None  # open file object holding the flock
        # Entity-name caches so the event path never resolves names over the
        # network (a per-event get_entity is a classic flood-wait trigger).
        self._chat_names: dict[int, str] = {}
        self._sender_names: dict[int, str] = {}
        # Per-chat max outgoing message id the peer has read (✓✓ threshold).
        self._read_outbox: dict[int, int] = {}
        # Last known presence per private chat, fed by dialog fetches and
        # UpdateUserStatus — never resolved over the network per event.
        self._statuses: dict[int, PeerStatus] = {}
        self.on_message: Callable[[MessageItem], None] | None = None
        self.on_edit: Callable[[MessageItem], None] | None = None
        self.on_read: Callable[[int, int], None] | None = None  # chat_id, max_id
        # chat_id, sender name ("" if unknown), action text (None = cancelled)
        self.on_typing: Callable[[int, str, str | None], None] | None = None
        self.on_status: Callable[[int, PeerStatus], None] | None = None

    @property
    def connected(self) -> bool:
        return self.client is not None and self.client.is_connected()

    def _acquire_lock(self) -> None:
        if self._lock_fd is not None:
            return
        lock_path = session_file().with_suffix(".lock")
        fd = open(lock_path, "w")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fd.close()
            raise AlreadyRunningError(
                "another tgtui instance is already using this session"
            ) from None
        self._lock_fd = fd

    def _release_lock(self) -> None:
        if self._lock_fd is not None:
            self._lock_fd.close()
            self._lock_fd = None

    async def connect(self, api_id: int, api_hash: str) -> None:
        if self.connected and self._creds == (api_id, api_hash):
            return
        # Credentials changed (or client is stale): rebuild. Telethon only
        # validates api_id/api_hash at the first real request, so a connected
        # client is no proof the old credentials were good.
        await self.disconnect()
        self._acquire_lock()
        uname = platform.uname()
        client = TelegramClient(
            str(session_file()),
            api_id,
            api_hash,
            # Honest device metadata: third-party MTProto logins that imitate
            # official clients are a known account-ban trigger.
            device_model=f"{uname.system} {uname.machine}".strip() or "PC",
            system_version=uname.release or "unknown",
            app_version=__version__,
            flood_sleep_threshold=FLOOD_SLEEP_THRESHOLD,
            # Safe now that the event path never touches the network: updates
            # are delivered in order instead of racing in per-update tasks.
            sequential_updates=True,
        )
        client.parse_mode = None
        log.info("connecting to Telegram")
        try:
            await asyncio.wait_for(client.connect(), timeout=CONNECT_TIMEOUT)
        except (TimeoutError, asyncio.TimeoutError):
            log.warning("connect timed out after %ss", CONNECT_TIMEOUT)
            await client.disconnect()
            raise ConnectionError(
                f"timed out after {CONNECT_TIMEOUT}s — check your network and retry"
            ) from None
        log.info("connected")
        secure_session_file()
        client.add_event_handler(self._handle_new_message, events.NewMessage())
        client.add_event_handler(self._handle_edited, events.MessageEdited())
        client.add_event_handler(self._handle_raw, events.Raw())
        self.client = client
        self._creds = (api_id, api_hash)

    async def disconnect(self) -> None:
        if self.client is not None:
            await self.client.disconnect()
            self.client = None
            self._creds = None
        self._release_lock()

    # -- Login state machine (driven by the onboarding screen) ---------------

    async def is_authorized(self) -> bool:
        try:
            authorized = await asyncio.wait_for(
                self.client.is_user_authorized(), timeout=RPC_TIMEOUT
            )
        except (TimeoutError, asyncio.TimeoutError):
            raise ConnectionError(
                f"Telegram did not answer within {RPC_TIMEOUT}s — retry"
            ) from None
        log.info("authorized: %s", authorized)
        return authorized

    async def send_code(self, phone: str) -> None:
        sent = await self.client.send_code_request(phone)
        self._phone = phone
        self._code_hash = sent.phone_code_hash

    async def sign_in_code(self, code: str) -> None:
        """May raise SessionPasswordNeededError (2FA) among others."""
        await self.client.sign_in(
            phone=self._phone, code=code, phone_code_hash=self._code_hash
        )
        secure_session_file()

    async def sign_in_password(self, password: str) -> None:
        await self.client.sign_in(password=password)
        secure_session_file()

    async def catch_up(self) -> None:
        try:
            await self.client.catch_up()
        except Exception:
            pass  # best-effort gap fill; a manual refresh covers the rest

    # -- Data access ---------------------------------------------------------

    async def fetch_dialogs(self, limit: int = 60) -> list[ChatItem]:
        """First page only — a full iter_dialogs() on a big account is a
        classic flood-wait trigger."""
        chats: list[ChatItem] = []
        async for dialog in self.client.iter_dialogs(limit=limit):
            message = dialog.message
            preview = (message.message or "") if message else ""
            if message is not None and not preview and message.media:
                preview = "[media]"
            title = dialog.name or "Unnamed chat"
            self._chat_names[dialog.id] = title
            self._read_outbox[dialog.id] = dialog.dialog.read_outbox_max_id or 0
            if dialog.id > 0:  # private chat: the peer's name is the title
                self._sender_names.setdefault(dialog.id, title)
                if isinstance(dialog.entity, tl.User):
                    self._statuses[dialog.id] = self._peer_status(dialog.entity)
            chats.append(
                ChatItem(
                    id=dialog.id,
                    title=title,
                    unread=dialog.unread_count or 0,
                    last_message=preview.replace("\n", " "),
                    last_message_id=message.id if message else 0,
                    pinned=bool(dialog.pinned),
                    username=getattr(dialog.entity, "username", "") or "",
                )
            )
        return chats

    async def search_contacts(self, query: str, limit: int = 15) -> list[ChatItem]:
        """Server-side search over contacts and public chats/usernames."""
        from telethon.tl.functions.contacts import SearchRequest

        try:
            result = await asyncio.wait_for(
                self.client(SearchRequest(q=query, limit=limit)), timeout=10
            )
        except Exception:
            log.warning("contact search failed", exc_info=True)
            return []
        items: list[ChatItem] = []
        for user in result.users:
            if getattr(user, "deleted", False) or getattr(user, "bot", False):
                pass  # keep bots and hide deleted accounts below
            if getattr(user, "deleted", False):
                continue
            name = utils.get_display_name(user) or (user.username or "Unknown")
            self._sender_names[user.id] = name
            self._chat_names[user.id] = name
            self._statuses[user.id] = self._peer_status(user)
            items.append(ChatItem(id=user.id, title=name, username=user.username or ""))
        for chat in result.chats:
            marked = utils.get_peer_id(chat)
            title = getattr(chat, "title", "") or "Unnamed chat"
            self._chat_names[marked] = title
            items.append(
                ChatItem(
                    id=marked,
                    title=title,
                    username=getattr(chat, "username", "") or "",
                )
            )
        return items

    async def fetch_history(
        self, chat_id: int, limit: int = 50, offset_id: int = 0, add_offset: int = 0
    ) -> list[MessageItem]:
        """A page of history, oldest first.

        History is a newest-first list; `offset_id` starts the page just after
        that message and `add_offset` then slides the start deeper into the
        past — so a NEGATIVE `add_offset` walks back towards the present.
        That one knob covers all three directions the UI needs:

        - newest page:  offset_id=0
        - older page:   offset_id=<oldest on screen>
        - newer page:   offset_id=<newest on screen>, add_offset=-limit
        - around an id: offset_id=<target>, add_offset=-limit // 2

        The last two include the offset message itself; the UI dedups by id.
        """
        messages: list[MessageItem] = []
        async for message in self.client.iter_messages(
            chat_id, limit=limit, offset_id=offset_id, add_offset=add_offset
        ):
            messages.append(await self._to_item(message, allow_fetch=True))
        messages.reverse()  # iter_messages yields newest first
        return messages

    async def fetch_messages(
        self, chat_id: int, ids: list[int]
    ) -> dict[int, MessageItem]:
        """The named messages, by id — ONE request for the whole list.

        `get_messages(ids=[...])` batches server-side, so resolving the
        originals quoted by a whole page of replies costs a single RPC, not
        one per reply. Batch contexts only (opening a chat, a jump); the event
        path resolves quotes from what is already on screen or not at all.

        Telegram puts `None` in place of a message it will not return, so the
        result is a mapping of what actually came back rather than a list.
        """
        if not ids:
            return {}
        messages = await self.client.get_messages(chat_id, ids=ids)
        found: dict[int, MessageItem] = {}
        for message in messages:
            if message is None or isinstance(message, tl.MessageEmpty):
                continue  # deleted, or in a chat we may not read
            found[message.id] = await self._to_item(message, allow_fetch=True)
        return found

    async def send(
        self, chat_id: int, text: str, reply_to: int | None = None
    ) -> MessageItem:
        """reply_to is a bare message id — Telethon puts it straight in the
        request, so answering a message costs no extra round trip."""
        message = await self.client.send_message(
            chat_id, text, parse_mode=None, reply_to=reply_to
        )
        item = await self._to_item(message, allow_fetch=True)
        if reply_to is not None and item.reply_to_id is None:
            # Telegram answers a send with a short update that carries no reply
            # header, so the message we just built looks like it answers
            # nothing and would render without its quote until the chat is
            # reloaded. We asked for the target, so we already know it.
            item = replace(item, reply_to_id=reply_to)
        return item

    async def edit(self, chat_id: int, message_id: int, text: str) -> MessageItem:
        """message_id is a bare id, like reply_to — no resolution round trip.

        Telegram refuses edits of other people's messages and of anything past
        the per-chat time window; that error is left to surface, since only the
        server knows which of the two applies.
        """
        message = await self.client.edit_message(
            chat_id, message_id, text, parse_mode=None
        )
        return await self._to_item(message, allow_fetch=True)

    async def mark_read(self, chat_id: int) -> None:
        try:
            await self.client.send_read_acknowledge(chat_id)
        except Exception:
            pass  # read receipts are cosmetic; never let them break the UI

    async def fetch_status(self, chat_id: int) -> PeerStatus | None:
        """Fresh presence for a private chat (a GetUsers RPC under the hood).

        Only called when the user opens a chat — never from the event path.
        Falls back to the cached status on failure; None for groups/channels.
        """
        if chat_id <= 0:
            return None
        try:
            user = await asyncio.wait_for(
                self.client.get_entity(chat_id), timeout=RPC_TIMEOUT
            )
        except Exception:
            log.debug("status fetch failed for %s", chat_id, exc_info=True)
            return self._statuses.get(chat_id)
        if not isinstance(user, tl.User):
            return None
        status = self._peer_status(user)
        self._statuses[chat_id] = status
        return status

    # -- Internals -----------------------------------------------------------

    def _peer_status(self, user: tl.User) -> PeerStatus:
        return PeerStatus("bot") if user.bot else self._to_status(user.status)

    @staticmethod
    def _to_status(status) -> PeerStatus:
        if isinstance(status, tl.UserStatusOnline):
            return PeerStatus("online")
        if isinstance(status, tl.UserStatusOffline):
            return PeerStatus("offline", when=status.was_online)
        if isinstance(status, tl.UserStatusRecently):
            return PeerStatus("recently")
        if isinstance(status, tl.UserStatusLastWeek):
            return PeerStatus("within_week")
        if isinstance(status, tl.UserStatusLastMonth):
            return PeerStatus("within_month")
        return PeerStatus("hidden")  # UserStatusEmpty or privacy-hidden

    async def _to_item(self, message, allow_fetch: bool = False) -> MessageItem:
        """Convert a Telethon message to a plain model.

        allow_fetch only holds in batch contexts (history, send result) where
        entities are bundled and a stray network resolve is rare and cheap.
        The live event path must stay network-free and falls back to caches.
        """
        chat_id = message.chat_id or 0
        sender_id = message.sender_id or 0
        if message.out:
            sender_name = "You"
        else:
            sender = message.sender  # cached entity, never a network call
            if sender is None and allow_fetch:
                try:
                    sender = await message.get_sender()
                except Exception:
                    sender = None
            if sender is not None:
                sender_name = utils.get_display_name(sender) or "Unknown"
                self._sender_names[sender_id] = sender_name
            else:
                sender_name = self._sender_names.get(
                    sender_id, self._chat_names.get(chat_id, "Unknown")
                )
        chat = message.chat  # cached entity, never a network call
        if chat is None and allow_fetch:
            try:
                chat = await message.get_chat()
            except Exception:
                chat = None
        if chat is not None:
            chat_title = utils.get_display_name(chat) or ""
            if chat_title:
                self._chat_names[chat_id] = chat_title
        else:
            chat_title = self._chat_names.get(chat_id, "")
        text = message.message or ""
        if not text and message.media:
            text = "[media — not supported yet]"
        reply_to_sender, reply_to_text = self._reply_preview(message)
        return MessageItem(
            id=message.id,
            chat_id=chat_id,
            sender=sender_name,
            text=text,
            date=message.date,
            out=bool(message.out),
            chat_title=chat_title,
            edited=message.edit_date is not None,
            read=bool(message.out) and message.id <= self._read_outbox.get(chat_id, 0),
            # None unless this really answers a message: `reply_to` also
            # carries story replies, and Telethon's property already filters
            # those out for us.
            reply_to_id=message.reply_to_msg_id,
            reply_to_sender=reply_to_sender,
            reply_to_text=reply_to_text,
        )

    def _reply_preview(self, message) -> tuple[str, str]:
        """Whatever the reply header already tells us about the original.

        This is the only free source of quote text: `get_reply_message()` is
        an RPC and the event path may not spend one. Telethon keeps no message
        database either, so anything not answered here is left to the screen,
        which looks at the messages it already holds before paying for a
        single batched lookup.

        `quote_text` is present when the sender quoted an excerpt rather than
        the whole message — then it IS what Telegram itself shows, so it wins.
        """
        header = message.reply_to
        if not isinstance(header, tl.MessageReplyHeader):
            return "", ""
        sender = message.reply_to_sender  # set for cross-chat replies only
        name = utils.get_display_name(sender) if sender is not None else ""
        return name or "", header.quote_text or ""

    async def _handle_new_message(self, event) -> None:
        if self.on_message is None:
            return
        try:
            item = await self._to_item(event.message)
        except Exception:
            log.warning("dropped incoming message update", exc_info=True)
            return
        self.on_message(item)

    _ACTION_TEXT = [
        (tl.SendMessageTypingAction, "typing…"),
        (tl.SendMessageRecordAudioAction, "recording a voice message…"),
        (tl.SendMessageUploadAudioAction, "sending a voice message…"),
        (tl.SendMessageRecordVideoAction, "recording a video…"),
        (tl.SendMessageUploadVideoAction, "sending a video…"),
        (tl.SendMessageUploadPhotoAction, "sending a photo…"),
        (tl.SendMessageUploadDocumentAction, "sending a file…"),
        (tl.SendMessageRecordRoundAction, "recording a video message…"),
        (tl.SendMessageUploadRoundAction, "sending a video message…"),
        (tl.SendMessageGeoLocationAction, "sending a location…"),
        (tl.SendMessageChooseStickerAction, "choosing a sticker…"),
        (tl.SendMessageGamePlayAction, "playing a game…"),
    ]

    def _action_text(self, action) -> str | None:
        if isinstance(action, tl.SendMessageCancelAction):
            return None
        for cls, text in self._ACTION_TEXT:
            if isinstance(action, cls):
                return text
        return "doing something…"

    def _emit_typing(self, chat_id: int, user_id: int | None, action) -> None:
        if self.on_typing is None:
            return
        name = self._sender_names.get(user_id, "") if user_id else ""
        self.on_typing(chat_id, name, self._action_text(action))

    async def _handle_raw(self, update) -> None:
        """Read receipts and typing hints arrive only as raw MTProto updates.

        Nothing here may touch the network — cache lookups only.
        """
        if isinstance(update, tl.UpdateUserStatus):
            status = self._to_status(update.status)
            self._statuses[update.user_id] = status
            if self.on_status is not None:
                self.on_status(update.user_id, status)
            return
        if isinstance(update, tl.UpdateReadHistoryOutbox):
            chat_id = utils.get_peer_id(update.peer)
        elif isinstance(update, tl.UpdateReadChannelOutbox):
            chat_id = utils.get_peer_id(tl.PeerChannel(update.channel_id))
        elif isinstance(update, tl.UpdateUserTyping):
            self._emit_typing(update.user_id, update.user_id, update.action)
            return
        elif isinstance(update, tl.UpdateChatUserTyping):
            user_id = (
                update.from_id.user_id
                if isinstance(update.from_id, tl.PeerUser)
                else None
            )
            self._emit_typing(
                utils.get_peer_id(tl.PeerChat(update.chat_id)),
                user_id,
                update.action,
            )
            return
        elif isinstance(update, tl.UpdateChannelUserTyping):
            user_id = (
                update.from_id.user_id
                if isinstance(update.from_id, tl.PeerUser)
                else None
            )
            self._emit_typing(
                utils.get_peer_id(tl.PeerChannel(update.channel_id)),
                user_id,
                update.action,
            )
            return
        else:
            return
        # Read-outbox branch (first two cases fall through to here).
        known = self._read_outbox.get(chat_id, 0)
        if update.max_id > known:
            self._read_outbox[chat_id] = update.max_id
            if self.on_read is not None:
                self.on_read(chat_id, update.max_id)

    async def _handle_edited(self, event) -> None:
        if self.on_edit is None:
            return
        try:
            item = await self._to_item(event.message)
        except Exception:
            log.warning("dropped message-edit update", exc_info=True)
            return
        self.on_edit(item)
