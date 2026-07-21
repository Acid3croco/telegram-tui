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
    pinned: bool = False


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
