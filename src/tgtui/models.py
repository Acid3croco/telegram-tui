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
