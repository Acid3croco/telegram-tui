"""Main screen: chat list sidebar, message pane, composer.

The screen keeps its own in-memory cache of dialogs and visible messages —
Telethon provides the socket, not a database, so unread counts, previews and
dedup all live here.
"""

from __future__ import annotations

from rich.text import Text
from telethon.errors import FloodWaitError
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, Label, ListItem, ListView, Static

from ..models import ChatItem, MessageItem

SIDEBAR_PREVIEW_LEN = 34


class ChatList(ListView):
    BINDINGS = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
    ]


class ChatScreen(Screen):
    BINDINGS = [
        Binding("escape", "focus_chats", "Chat list"),
        Binding("r", "refresh", "Refresh"),
    ]

    class Incoming(Message):
        def __init__(self, item: MessageItem) -> None:
            super().__init__()
            self.item = item

    class Edited(Message):
        def __init__(self, item: MessageItem) -> None:
            super().__init__()
            self.item = item

    def __init__(self) -> None:
        super().__init__()
        self.chats: list[ChatItem] = []
        self.current_chat_id: int | None = None
        self._row_labels: dict[int, Label] = {}
        self._msg_widgets: dict[int, Static] = {}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            yield ChatList(id="chats")
            with Vertical(id="content"):
                yield VerticalScroll(id="messages")
                yield Input(
                    placeholder="Type a message — Enter to send, Esc for chat list",
                    id="composer",
                )
        yield Footer()

    def on_mount(self) -> None:
        service = self.app.service
        service.on_message = lambda item: self.post_message(self.Incoming(item))
        service.on_edit = lambda item: self.post_message(self.Edited(item))
        self.run_worker(self._load_dialogs(), exclusive=True, group="dialogs")
        self.run_worker(self.app.service.catch_up(), group="catchup")

    # -- Sidebar -------------------------------------------------------------

    async def _load_dialogs(self) -> None:
        chat_list = self.query_one("#chats", ChatList)
        try:
            self.chats = await self.app.service.fetch_dialogs()
        except FloodWaitError as exc:
            self.notify(
                f"Telegram rate limit — retry in {exc.seconds}s (press r).",
                severity="warning",
            )
            return
        except Exception as exc:
            self.notify(f"Could not load chats: {exc}", severity="error")
            return
        await chat_list.clear()
        self._row_labels.clear()
        for chat in self.chats:
            label = Label(self._chat_label(chat))
            self._row_labels[chat.id] = label
            await chat_list.append(ListItem(label))
        if self.current_chat_id is None:
            chat_list.focus()
            if self.chats:
                chat_list.index = 0

    def _chat_label(self, chat: ChatItem) -> Text:
        title = chat.title
        parts: list[tuple[str, str] | str] = []
        if chat.pinned:
            parts.append(("📌 ", ""))
        parts.append((title, "bold"))
        if chat.unread:
            parts.append((f" ({chat.unread})", "bold yellow"))
        preview = chat.last_message[:SIDEBAR_PREVIEW_LEN]
        text = Text.assemble(*parts)
        if preview:
            text.append("\n")
            text.append(preview, style="dim")
        text.truncate(200)
        return text

    def _refresh_row(self, chat: ChatItem) -> None:
        label = self._row_labels.get(chat.id)
        if label is not None:
            label.update(self._chat_label(chat))

    def _find_chat(self, chat_id: int) -> ChatItem | None:
        for chat in self.chats:
            if chat.id == chat_id:
                return chat
        return None

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        index = self.query_one("#chats", ChatList).index
        if index is None or not (0 <= index < len(self.chats)):
            return
        self._open_chat(self.chats[index])

    def _open_chat(self, chat: ChatItem) -> None:
        self.current_chat_id = chat.id
        chat.unread = 0
        self._refresh_row(chat)
        self.query_one("#composer", Input).focus()
        self.run_worker(self._load_history(chat.id), exclusive=True, group="history")

    async def _load_history(self, chat_id: int) -> None:
        container = self.query_one("#messages", VerticalScroll)
        await container.remove_children()
        self._msg_widgets.clear()
        try:
            messages = await self.app.service.fetch_history(chat_id)
        except FloodWaitError as exc:
            self.notify(
                f"Telegram rate limit — retry in {exc.seconds}s.", severity="warning"
            )
            return
        except Exception as exc:
            self.notify(f"Could not load messages: {exc}", severity="error")
            return
        if chat_id != self.current_chat_id:
            return  # user already moved to another chat
        for item in messages:
            self._append_message(item)
        container.scroll_end(animate=False)
        self.run_worker(self.app.service.mark_read(chat_id), group="read")

    # -- Messages ------------------------------------------------------------

    def _render_message(self, item: MessageItem) -> Text:
        when = item.date.astimezone().strftime("%H:%M") if item.date else ""
        style = "bold green" if item.out else "bold cyan"
        # Message bodies are appended as plain Text: a chat message containing
        # [bold] or ANSI escapes must never become terminal formatting.
        text = Text.assemble((item.sender, style), (f"  {when}", "dim"))
        if item.edited:
            text.append("  (edited)", style="dim italic")
        text.append("\n")
        text.append(item.text)
        return text

    def _append_message(self, item: MessageItem) -> None:
        if item.id in self._msg_widgets:
            return
        widget = Static(
            self._render_message(item),
            classes="msg out" if item.out else "msg",
        )
        self._msg_widgets[item.id] = widget
        self.query_one("#messages", VerticalScroll).mount(widget)

    def on_chat_screen_incoming(self, event: Incoming) -> None:
        item = event.item
        chat = self._find_chat(item.chat_id)
        if chat is None:
            chat = ChatItem(
                id=item.chat_id,
                title=item.chat_title or item.sender,
                last_message=item.text.replace("\n", " "),
                unread=0 if item.out else 1,
            )
            self.chats.append(chat)
            label = Label(self._chat_label(chat))
            self._row_labels[chat.id] = label
            self.query_one("#chats", ChatList).append(ListItem(label))
        else:
            chat.last_message = item.text.replace("\n", " ")
            if not item.out and item.chat_id != self.current_chat_id:
                chat.unread += 1
            self._refresh_row(chat)
        if item.chat_id == self.current_chat_id:
            container = self.query_one("#messages", VerticalScroll)
            self._append_message(item)
            container.scroll_end(animate=False)
            if not item.out:
                self.run_worker(self.app.service.mark_read(item.chat_id), group="read")

    def on_chat_screen_edited(self, event: Edited) -> None:
        item = event.item
        widget = self._msg_widgets.get(item.id)
        if widget is not None and item.chat_id == self.current_chat_id:
            widget.update(self._render_message(item))
        chat = self._find_chat(item.chat_id)
        if chat is not None:
            chat.last_message = item.text.replace("\n", " ")
            self._refresh_row(chat)

    # -- Composer ------------------------------------------------------------

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        if self.current_chat_id is None:
            self.notify("Select a chat first (Esc, then Enter on a chat).")
            return
        event.input.value = ""
        self.run_worker(self._send(self.current_chat_id, text), group="send")

    async def _send(self, chat_id: int, text: str) -> None:
        try:
            item = await self.app.service.send(chat_id, text)
        except FloodWaitError as exc:
            self.notify(
                f"Rate limited — wait {exc.seconds}s before sending.",
                severity="warning",
            )
            return
        except Exception as exc:
            self.notify(f"Send failed: {exc}", severity="error")
            return
        if chat_id == self.current_chat_id:
            self._append_message(item)
            self.query_one("#messages", VerticalScroll).scroll_end(animate=False)
        chat = self._find_chat(chat_id)
        if chat is not None:
            chat.last_message = item.text.replace("\n", " ")
            self._refresh_row(chat)

    # -- Actions -------------------------------------------------------------

    def action_focus_chats(self) -> None:
        self.query_one("#chats", ChatList).focus()

    def action_refresh(self) -> None:
        self.run_worker(self._load_dialogs(), exclusive=True, group="dialogs")
        if self.current_chat_id is not None:
            self.run_worker(
                self._load_history(self.current_chat_id),
                exclusive=True,
                group="history",
            )
