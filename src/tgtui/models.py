"""Plain data models shared between the Telegram service and the UI."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class ChatItem:
    id: int
    title: str
    unread: int = 0
    last_message: str = ""
    last_message_id: int = 0
    pinned: bool = False
    username: str = ""  # public @username, without the @


@dataclass
class PeerStatus:
    """Presence of a private-chat peer, Telegram-style.

    kind: "online" | "offline" | "recently" | "within_week" | "within_month"
          | "hidden" | "bot"
    """

    kind: str
    when: datetime | None = None  # "offline" only: the last-seen moment


@dataclass
class MessageItem:
    id: int
    chat_id: int
    sender: str
    text: str
    date: datetime | None
    out: bool = False
    chat_title: str = ""
    edited: bool = False
    read: bool = False  # outgoing only: True once the peer has seen it
    # The message this one answers. `reply_to_id` is set the moment Telegram
    # says this is a reply; the author and the text are filled in separately,
    # since resolving the original may cost a request and the event path is
    # never allowed to spend one. Both staying empty is a real state — the
    # original is gone or out of reach — and the UI says so rather than
    # pretending the message is not a reply at all.
    reply_to_id: int | None = None
    reply_to_sender: str = ""
    reply_to_text: str = ""
    # Whether the quoted original is one of ours, so the quote can keep the
    # same green/cyan the message header uses for its author.
    reply_to_out: bool = False

    @property
    def is_reply(self) -> bool:
        return self.reply_to_id is not None

    @property
    def quote_resolved(self) -> bool:
        return bool(self.reply_to_sender or self.reply_to_text)
