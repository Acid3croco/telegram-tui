"""Main screen: chat list sidebar, message pane, composer.

The screen keeps its own in-memory cache of dialogs and visible messages —
Telethon provides the socket, not a database, so unread counts, previews and
dedup all live here. Selection is resolved from the row's own chat id, never
from list indices, so concurrent updates can't open the wrong chat.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rich.text import Text
from telethon.errors import FloodWaitError, SlowModeWaitError
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, Label, ListItem, ListView, Static

from ..models import ChatItem, MessageItem, PeerStatus

SIDEBAR_PREVIEW_LEN = 34

# Marks on a MessageBlock: where the Up/Down cursor sits, and which message
# the next Enter will answer or rewrite. Styled in tgtui.tcss.
SELECTED_CLASS = "selected"
REPLYING_CLASS = "replying"
EDITING_CLASS = "editing"


def _relative_time(when: datetime) -> str:
    when = when.astimezone()
    now = datetime.now(when.tzinfo)
    delta = now - when
    if delta < timedelta(minutes=1):
        return "just now"
    if delta < timedelta(hours=1):
        minutes = int(delta.total_seconds() // 60)
        return f"{minutes} minute{'s' if minutes > 1 else ''} ago"
    if when.date() == now.date():
        return f"today at {when:%H:%M}"
    if when.date() == now.date() - timedelta(days=1):
        return f"yesterday at {when:%H:%M}"
    return f"on {when:%d.%m.%Y}"


def status_text(status: PeerStatus | None) -> str:
    """Telegram-style presence line for the chat header."""
    if status is None:
        return ""
    if status.kind == "online":
        return "online"
    if status.kind == "bot":
        return "bot"
    if status.kind == "recently":
        return "last seen recently"
    if status.kind == "within_week":
        return "last seen within a week"
    if status.kind == "within_month":
        return "last seen within a month"
    if status.kind == "offline" and status.when is not None:
        return f"last seen {_relative_time(status.when)}"
    return "last seen a long time ago"


class ChatRow(ListItem):
    def __init__(self, label: Label, chat_id: int) -> None:
        super().__init__(label)
        self.chat_id = chat_id
        self.chat_label = label


class ChatList(ListView):
    BINDINGS = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        # Right arrow opens the highlighted chat — mirror of the composer's
        # left-arrow-back-to-sidebar.
        Binding("right", "select_cursor", "Open chat", show=False),
    ]


def _render_header(item: MessageItem, boundary: int | None = None) -> Text:
    when = item.date.astimezone().strftime("%H:%M") if item.date else ""
    style = "bold green" if item.out else "bold cyan"
    # Plain Text: a sender name containing [bold] must never become markup.
    text = Text.assemble((item.sender, style), (f"  {when}", "dim"))
    if item.out:
        # ✓ = sent; ✓✓ only on the LAST seen message — seeing message N
        # implies everything before it was seen, so older marks are noise.
        if item.id == boundary:
            text.append("  ✓✓", style="dim green")
        elif not item.read:
            text.append("  ✓", style="dim green")
    if item.edited:
        text.append("  (edited)", style="dim italic")
    return text


class MessageBlock(Vertical):
    """One message, rendered as two widgets: the `sender  14:02  ✓✓` header
    and the body.

    They are deliberately separate. Textual's double-click selects the whole
    widget it lands on (`Widget._on_click`, `chain == 2`), so a single widget
    holding both would hand you the sender name, the timestamp and the read
    marks every time you tried to grab the text.
    """

    def __init__(self, item: MessageItem, boundary: int | None = None) -> None:
        super().__init__(classes="msg out" if item.out else "msg")
        self._header = Static(_render_header(item, boundary), classes="msg-header")
        # Message bodies are appended as plain Text: a chat message containing
        # [bold] or ANSI escapes must never become terminal formatting.
        self._body = Static(Text(item.text), classes="msg-body")

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._body

    def update(self, item: MessageItem, boundary: int | None = None) -> None:
        self._header.update(_render_header(item, boundary))
        self._body.update(Text(item.text))


class MessagePane(VerticalScroll):
    """Message scroller that announces when the user reaches the top
    (backfill older history) or the bottom (hide the new-message pill).

    It also holds focus during message selection. The cursor itself lives on
    the screen, which owns the message widgets — hence the `screen.` actions.
    """

    BINDINGS = [
        Binding("up", "screen.move_selection(-1)", "Older", show=False),
        Binding("down", "screen.move_selection(1)", "Newer", show=False),
        Binding("right", "screen.reply_to_selection", "Reply", show=False),
        Binding("left", "screen.edit_selection", "Edit", show=False),
        Binding("escape", "screen.cancel_selection", "Back", show=False),
    ]

    class NearTop(Message):
        pass

    class AtBottom(Message):
        pass

    @property
    def at_bottom(self) -> bool:
        return self.scroll_y >= self.max_scroll_y - 1

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if new_value < 3 and new_value < old_value:
            self.post_message(self.NearTop())
        if new_value > old_value and self.at_bottom:
            self.post_message(self.AtBottom())


class Composer(Input):
    """The message input. When empty, navigation keys act on the chat
    instead of the (nonexistent) text: Left returns to the chat list,
    Up starts picking a message to answer or edit, Home/End jump to the
    top/bottom of the conversation."""

    BINDINGS = [
        # Textual binds both of these to delete_right_word — forward deletion,
        # the opposite of readline, browsers and macOS. Terminals that deliver
        # them as distinct keys (rather than as backspace or ctrl+w) otherwise
        # eat the word AHEAD of the cursor.
        Binding("ctrl+backspace", "delete_left_word", "Delete word", show=False),
        Binding("alt+backspace", "delete_left_word", "Delete word", show=False),
    ]

    def __init__(self, **kwargs) -> None:
        # Textual selects the whole value on focus. Stepping out to the sidebar
        # and back would leave a half-typed message selected, and the next
        # keystroke would silently replace all of it.
        super().__init__(select_on_focus=False, **kwargs)
        # Set by the screen. Escape is already the screen-wide "back to the
        # chat list" key; cancelling a reply or an edit has to shadow it, but
        # only for as long as there is one of them to cancel.
        self.armed = False

    class FocusSidebar(Message):
        pass

    class ScrollRequest(Message):
        def __init__(self, to_end: bool) -> None:
            super().__init__()
            self.to_end = to_end

    class SelectMessages(Message):
        pass

    class Disarm(Message):
        pass

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "escape" and self.armed:
            event.stop()
            event.prevent_default()
            self.post_message(self.Disarm())
            return
        if not self.value and event.key in ("left", "up", "home", "end"):
            event.stop()
            event.prevent_default()
            if event.key == "left":
                self.post_message(self.FocusSidebar())
            elif event.key == "up":
                self.post_message(self.SelectMessages())
            else:
                self.post_message(self.ScrollRequest(to_end=event.key == "end"))
            return
        await super()._on_key(event)


class ChatScreen(Screen):
    BINDINGS = [
        Binding("escape", "focus_chats", "Chat list"),
        # priority=True: the composer's Input binds ctrl+k natively
        # (delete-to-end-of-line) and would otherwise swallow it.
        Binding("ctrl+k", "search", "Search", priority=True),
        Binding("r", "refresh", "Refresh"),
        # Input doesn't consume PgUp/PgDn, so these work while typing.
        Binding("pageup", "scroll_messages(-1)", "Scroll msgs", show=False),
        Binding("pagedown", "scroll_messages(1)", "Scroll msgs", show=False),
    ]

    class Incoming(Message):
        def __init__(self, item: MessageItem) -> None:
            super().__init__()
            self.item = item

    class Edited(Message):
        def __init__(self, item: MessageItem) -> None:
            super().__init__()
            self.item = item

    class ReadMark(Message):
        def __init__(self, chat_id: int, max_id: int) -> None:
            super().__init__()
            self.chat_id = chat_id
            self.max_id = max_id

    class Typing(Message):
        def __init__(self, chat_id: int, name: str, action: str | None) -> None:
            super().__init__()
            self.chat_id = chat_id
            self.name = name
            self.action = action  # None means the action was cancelled

    class StatusChanged(Message):
        def __init__(self, chat_id: int, status: PeerStatus) -> None:
            super().__init__()
            self.chat_id = chat_id
            self.status = status

    def __init__(self) -> None:
        super().__init__()
        self.chats: list[ChatItem] = []
        self.current_chat_id: int | None = None
        self._row_labels: dict[int, Label] = {}
        self._msg_widgets: dict[int, Static] = {}
        self._msg_items: dict[int, MessageItem] = {}
        self._reloading_dialogs = False
        self._loading_chat_id: int | None = None
        self._live_buffer: list[MessageItem] = []
        # Transient typing/recording hints: chat_id -> (display text, timer).
        # Telegram actions are valid for ~6s unless renewed or cancelled.
        self._typing: dict[int, tuple[str, object]] = {}
        # Last known presence per private chat (header subtitle).
        self._statuses: dict[int, PeerStatus] = {}
        # Id of the newest outgoing message the peer has seen (✓✓ position).
        self._boundary: int | None = None
        # Message-selection cursor (None = not selecting), the message the next
        # Enter will answer and the one it will rewrite (None = a plain new
        # message). The last two are mutually exclusive.
        self._selected_id: int | None = None
        self._reply_to_id: int | None = None
        self._editing_id: int | None = None
        self._backfilling = False
        self._history_exhausted: set[int] = set()  # chats with no older msgs

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            yield ChatList(id="chats")
            with Vertical(id="content"):
                yield Static("", id="chat-header", classes="hidden")
                yield MessagePane(id="messages")
                yield Static("↓ new messages ↓", id="new-msg-pill", classes="hidden")
                yield Composer(
                    placeholder="Type a message — Enter to send, Esc for chat list",
                    id="composer",
                )
        yield Footer()

    def on_mount(self) -> None:
        service = self.app.service
        service.on_message = lambda item: self.post_message(self.Incoming(item))
        service.on_edit = lambda item: self.post_message(self.Edited(item))
        service.on_read = lambda chat_id, max_id: self.post_message(
            self.ReadMark(chat_id, max_id)
        )
        service.on_typing = lambda chat_id, name, action: self.post_message(
            self.Typing(chat_id, name, action)
        )
        service.on_status = lambda chat_id, status: self.post_message(
            self.StatusChanged(chat_id, status)
        )
        # Keep relative "last seen N minutes ago" lines from going stale.
        self.set_interval(30, self._refresh_header)
        self.run_worker(self._load_all_dialogs(), exclusive=True, group="dialogs")
        self.run_worker(self.app.service.catch_up(), group="catchup")

    # -- Sidebar -------------------------------------------------------------

    async def _load_all_dialogs(self) -> None:
        """Paint fast from the first page, then fill in the full list."""
        await self._load_dialogs(limit=60)
        await self._load_dialogs(limit=500)

    async def _load_dialogs(self, limit: int = 60) -> None:
        chat_list = self.query_one("#chats", ChatList)
        try:
            fetched = await self.app.service.fetch_dialogs(limit=limit)
        except FloodWaitError as exc:
            self.notify(
                f"Telegram rate limit — retry in {exc.seconds}s (press r).",
                severity="warning",
            )
            return
        except Exception as exc:
            self.notify(f"Could not load chats: {exc}", severity="error", markup=False)
            return
        self._reloading_dialogs = True
        try:
            self.chats = fetched
            await chat_list.clear()
            self._row_labels.clear()
            for chat in list(self.chats):
                await self._append_row(chat_list, chat)
            # Chats that arrived via live events while the rebuild yielded to
            # the event loop have no row yet — reconcile them.
            for chat in list(self.chats):
                if chat.id not in self._row_labels:
                    await self._append_row(chat_list, chat)
        finally:
            self._reloading_dialogs = False
        self._restore_cursor(chat_list)

    async def _append_row(self, chat_list: ChatList, chat: ChatItem) -> None:
        label = Label(self._chat_label(chat))
        self._row_labels[chat.id] = label
        await chat_list.append(ChatRow(label, chat.id))

    def _restore_cursor(self, chat_list: ChatList) -> None:
        if not self.chats:
            return
        index = 0
        if self.current_chat_id is not None:
            for i, chat in enumerate(self.chats):
                if chat.id == self.current_chat_id:
                    index = i
                    break
        chat_list.index = index
        if self.current_chat_id is None:
            chat_list.focus()

    def _chat_label(self, chat: ChatItem) -> Text:
        parts: list[tuple[str, str]] = []
        if chat.pinned:
            parts.append(("📌 ", ""))
        parts.append((chat.title, "bold"))
        if chat.unread:
            parts.append((f" ({chat.unread})", "bold yellow"))
        text = Text.assemble(*parts)
        typing = self._typing.get(chat.id)
        if typing is not None:
            text.append("\n")
            text.append(typing[0][:SIDEBAR_PREVIEW_LEN], style="italic cyan")
        elif chat.last_message:
            text.append("\n")
            text.append(chat.last_message[:SIDEBAR_PREVIEW_LEN], style="dim")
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
        chat_id = getattr(event.item, "chat_id", None)
        chat = self._find_chat(chat_id) if chat_id is not None else None
        if chat is not None:
            self._open_chat(chat)

    def _open_chat(self, chat: ChatItem) -> None:
        if chat.id == self.current_chat_id:
            # Already open — just hand focus back to the composer.
            self.query_one("#composer", Input).focus()
            return
        self.current_chat_id = chat.id
        self._refresh_header()
        self.query_one("#composer", Input).focus()
        self.run_worker(self._load_history(chat.id), exclusive=True, group="history")
        self.run_worker(self._load_status(chat.id), exclusive=True, group="status")

    async def _load_status(self, chat_id: int) -> None:
        status = await self.app.service.fetch_status(chat_id)
        if status is None:
            return
        self._statuses[chat_id] = status
        if chat_id == self.current_chat_id:
            self._refresh_header()

    async def _load_history(self, chat_id: int) -> None:
        container = self.query_one("#messages", VerticalScroll)
        await container.remove_children()
        # All three point at widgets of the chat being left; an armed reply or
        # edit carried across would hit a message id from another chat.
        self._select_message(None)
        self._arm_reply(None)
        self._cancel_edit()
        self._msg_widgets.clear()
        self._msg_items.clear()
        self._boundary = None
        self._set_pill(False)
        self._loading_chat_id = chat_id
        self._live_buffer = []
        try:
            messages = await self.app.service.fetch_history(chat_id)
        except FloodWaitError as exc:
            self.notify(
                f"Telegram rate limit — retry in {exc.seconds}s.", severity="warning"
            )
            return
        except Exception as exc:
            self.notify(
                f"Could not load messages: {exc}", severity="error", markup=False
            )
            return
        finally:
            self._loading_chat_id = None
        if chat_id != self.current_chat_id:
            return  # user already moved to another chat
        for item in messages:
            self._append_message(item)
        # Live messages that arrived mid-fetch are newer than history; the
        # id-based dedup in _append_message absorbs any overlap.
        for item in sorted(self._live_buffer, key=lambda m: m.id):
            self._append_message(item)
        self._live_buffer = []
        self._update_read_marks()
        container.scroll_end(animate=False)
        chat = self._find_chat(chat_id)
        if chat is not None and chat.unread:
            chat.unread = 0
            self._refresh_row(chat)
        self.run_worker(self.app.service.mark_read(chat_id), group="read")

    def _set_pill(self, visible: bool) -> None:
        self.query_one("#new-msg-pill", Static).set_class(not visible, "hidden")

    def on_message_pane_at_bottom(self, event: MessagePane.AtBottom) -> None:
        self._set_pill(False)

    def on_message_pane_near_top(self, event: MessagePane.NearTop) -> None:
        self.run_worker(self._load_older(), exclusive=True, group="backfill")

    async def _load_older(self) -> None:
        chat_id = self.current_chat_id
        if (
            self._backfilling
            or chat_id is None
            or chat_id in self._history_exhausted
            or self._loading_chat_id is not None
            or not self._msg_items
        ):
            return
        self._backfilling = True
        try:
            oldest = min(self._msg_items)
            older = await self.app.service.fetch_history(chat_id, offset_id=oldest)
            if chat_id != self.current_chat_id:
                return
            if not older:
                self._history_exhausted.add(chat_id)
                return
            container = self.query_one("#messages", VerticalScroll)
            widgets = []
            for item in older:
                if item.id in self._msg_widgets:
                    continue
                widget = MessageBlock(item, self._boundary)
                self._msg_widgets[item.id] = widget
                self._msg_items[item.id] = item
                widgets.append(widget)
            if widgets:
                await container.mount(*widgets, before=0)
                # Keep the previously-oldest message in view so the reader
                # doesn't lose their place when content grows above.
                anchor = self._msg_widgets.get(oldest)
                if anchor is not None:
                    container.scroll_to_widget(anchor, top=True, animate=False)
        except FloodWaitError as exc:
            self.notify(
                f"Telegram rate limit — retry in {exc.seconds}s.", severity="warning"
            )
        except Exception as exc:
            self.notify(
                f"Could not load older messages: {exc}",
                severity="error",
                markup=False,
            )
        finally:
            self._backfilling = False

    # -- Messages ------------------------------------------------------------

    def _append_message(self, item: MessageItem) -> None:
        if item.id in self._msg_widgets:
            return
        widget = MessageBlock(item, self._boundary)
        self._msg_widgets[item.id] = widget
        self._msg_items[item.id] = item
        self.query_one("#messages", VerticalScroll).mount(widget)

    def _update_preview(self, chat: ChatItem, item: MessageItem) -> None:
        chat.last_message = item.text.replace("\n", " ")
        chat.last_message_id = item.id
        self._refresh_row(chat)

    def on_chat_screen_incoming(self, event: Incoming) -> None:
        item = event.item
        if not item.out:
            self._clear_typing(item.chat_id)  # a message ends the action
        chat = self._find_chat(item.chat_id)
        if chat is None:
            chat = ChatItem(
                id=item.chat_id,
                title=item.chat_title or item.sender,
                last_message=item.text.replace("\n", " "),
                last_message_id=item.id,
                unread=0 if item.out else 1,
            )
            self.chats.append(chat)
            if not self._reloading_dialogs:
                # During a rebuild the reconcile pass in _load_dialogs adds
                # the row; adding one here too would duplicate it.
                self.run_worker(
                    self._append_row(self.query_one("#chats", ChatList), chat),
                    group="rows",
                )
        else:
            if not item.out and item.chat_id != self.current_chat_id:
                chat.unread += 1
            self._update_preview(chat, item)
        if item.chat_id == self.current_chat_id:
            if self._loading_chat_id == item.chat_id:
                self._live_buffer.append(item)
                return
            pane = self.query_one("#messages", MessagePane)
            was_at_bottom = pane.at_bottom
            self._append_message(item)
            if was_at_bottom or item.out:
                pane.scroll_end(animate=False)
            else:
                # Reading older messages — don't yank the view down.
                self._set_pill(True)
            if not item.out:
                self.run_worker(self.app.service.mark_read(item.chat_id), group="read")

    # -- Read receipts and typing hints --------------------------------------

    def on_chat_screen_read_mark(self, event: ReadMark) -> None:
        if event.chat_id != self.current_chat_id:
            return
        changed = False
        for msg_id, item in self._msg_items.items():
            if item.out and not item.read and msg_id <= event.max_id:
                item.read = True
                changed = True
        if changed:
            self._update_read_marks()

    def _update_read_marks(self) -> None:
        read_ids = [i for i, it in self._msg_items.items() if it.out and it.read]
        self._boundary = max(read_ids) if read_ids else None
        for msg_id, item in self._msg_items.items():
            if item.out:
                self._msg_widgets[msg_id].update(item, self._boundary)

    def on_chat_screen_typing(self, event: Typing) -> None:
        old = self._typing.pop(event.chat_id, None)
        if old is not None:
            old[1].stop()
        if event.action is not None:
            display = f"{event.name} is {event.action}" if event.name else event.action
            timer = self.set_timer(
                6, lambda chat_id=event.chat_id: self._clear_typing(chat_id)
            )
            self._typing[event.chat_id] = (display, timer)
        chat = self._find_chat(event.chat_id)
        if chat is not None:
            self._refresh_row(chat)
        if event.chat_id == self.current_chat_id:
            self._refresh_header()

    def _clear_typing(self, chat_id: int) -> None:
        if self._typing.pop(chat_id, None) is None:
            return
        chat = self._find_chat(chat_id)
        if chat is not None:
            self._refresh_row(chat)
        if chat_id == self.current_chat_id:
            self._refresh_header()

    def on_chat_screen_status_changed(self, event: StatusChanged) -> None:
        self._statuses[event.chat_id] = event.status
        if event.chat_id == self.current_chat_id:
            self._refresh_header()

    def _refresh_header(self) -> None:
        """Chat title + presence subtitle; a live typing hint takes over
        the subtitle line while it is active, like Telegram Desktop."""
        header = self.query_one("#chat-header", Static)
        if self.current_chat_id is None:
            header.set_class(True, "hidden")
            return
        chat = self._find_chat(self.current_chat_id)
        # Titles and status lines are Telegram-controlled: plain Text only.
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append(chat.title if chat is not None else "", style="bold")
        text.append("\n")
        typing = self._typing.get(self.current_chat_id)
        if typing is not None:
            text.append(typing[0], style="italic cyan")
        else:
            status = self._statuses.get(self.current_chat_id)
            line = status_text(status)
            if line:
                style = "cyan" if status.kind == "online" else "dim"
                text.append(line, style=style)
        header.set_class(False, "hidden")
        header.update(text)

    def on_chat_screen_edited(self, event: Edited) -> None:
        item = event.item
        widget = self._msg_widgets.get(item.id)
        if widget is not None and item.chat_id == self.current_chat_id:
            # Keep _msg_items in step: _update_read_marks re-renders from it,
            # and a stale entry would put the pre-edit text back on screen.
            self._msg_items[item.id] = item
            widget.update(item, self._boundary)
        chat = self._find_chat(item.chat_id)
        if chat is not None and item.id == chat.last_message_id:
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
        if self._editing_id is not None:
            message_id = self._editing_id
            self._arm_edit(None)
            self.run_worker(
                self._edit(self.current_chat_id, message_id, text), group="edit"
            )
            return
        reply_to = self._reply_to_id
        self._arm_reply(None)
        self.run_worker(self._send(self.current_chat_id, text, reply_to), group="send")

    async def _send(self, chat_id: int, text: str, reply_to: int | None = None) -> None:
        try:
            item = await self.app.service.send(chat_id, text, reply_to=reply_to)
        except SlowModeWaitError as exc:
            self.notify(
                f"Slow mode — you can send again in {exc.seconds}s.",
                severity="warning",
            )
            self._restore_composer(text)
            return
        except FloodWaitError as exc:
            self.notify(
                f"Rate limited — wait {exc.seconds}s before sending.",
                severity="warning",
            )
            self._restore_composer(text)
            return
        except Exception as exc:
            self.notify(f"Send failed: {exc}", severity="error", markup=False)
            self._restore_composer(text)
            return
        if chat_id == self.current_chat_id:
            self._append_message(item)
            self.query_one("#messages", VerticalScroll).scroll_end(animate=False)
        chat = self._find_chat(chat_id)
        if chat is not None:
            self._update_preview(chat, item)

    async def _edit(self, chat_id: int, message_id: int, text: str) -> None:
        try:
            item = await self.app.service.edit(chat_id, message_id, text)
        except FloodWaitError as exc:
            self.notify(
                f"Rate limited — wait {exc.seconds}s before editing.",
                severity="warning",
            )
            self._restore_edit(chat_id, message_id, text)
            return
        except Exception as exc:
            self.notify(f"Edit failed: {exc}", severity="error", markup=False)
            self._restore_edit(chat_id, message_id, text)
            return
        # Telegram sends no edit update for your own edit — the new text comes
        # back in the response, so feed it through the one repaint path.
        self.post_message(self.Edited(item))

    def _restore_edit(self, chat_id: int, message_id: int, text: str) -> None:
        """A failed edit stays armed, mark and all, so the retry rewrites the
        message instead of posting it afresh — unless the user has moved on to
        another chat, where that id means nothing."""
        if chat_id != self.current_chat_id:
            return
        self._restore_composer(text)
        self._arm_edit(message_id)

    def _restore_composer(self, text: str) -> None:
        composer = self.query_one("#composer", Input)
        if not composer.value:  # don't clobber text typed since the failure
            composer.value = text
            composer.cursor_position = len(text)

    # -- Selecting a message to reply to or edit ------------------------------

    def on_composer_select_messages(self, event: Composer.SelectMessages) -> None:
        if not self._msg_items:
            return
        self._select_message(max(self._msg_items))
        self.query_one("#messages", MessagePane).focus()

    def on_composer_disarm(self, event: Composer.Disarm) -> None:
        self._cancel_edit()
        self._arm_reply(None)

    def _select_message(self, msg_id: int | None) -> None:
        pane = self.query_one("#messages", MessagePane)
        previous = self._msg_widgets.get(self._selected_id)
        if previous is not None:
            previous.remove_class(SELECTED_CLASS)
        self._selected_id = msg_id
        widget = self._msg_widgets.get(msg_id)
        if widget is not None:
            widget.add_class(SELECTED_CLASS)
            pane.scroll_to_widget(widget, animate=False)

    def _arm_reply(self, msg_id: int | None) -> None:
        """The mark on the target is the only thing telling the user that
        their next Enter answers a message instead of starting a new one."""
        previous = self._msg_widgets.get(self._reply_to_id)
        if previous is not None:
            previous.remove_class(REPLYING_CLASS)
        self._reply_to_id = msg_id
        widget = self._msg_widgets.get(msg_id)
        if widget is not None:
            widget.add_class(REPLYING_CLASS)
        self._sync_armed()

    def _arm_edit(self, msg_id: int | None) -> None:
        """Same reserved gutter as a reply in a colour of its own: rewriting a
        message and answering it are very different promises, and the composer
        looks identical in both."""
        previous = self._msg_widgets.get(self._editing_id)
        if previous is not None:
            previous.remove_class(EDITING_CLASS)
        self._editing_id = msg_id
        widget = self._msg_widgets.get(msg_id)
        if widget is not None:
            widget.add_class(EDITING_CLASS)
        self._sync_armed()

    def _cancel_edit(self) -> None:
        """Leaving edit mode takes the composer's contents with it: they are
        the message's own text, not something the user typed to send."""
        if self._editing_id is None:
            return
        self._arm_edit(None)
        self.query_one("#composer", Composer).value = ""

    def _sync_armed(self) -> None:
        """One flag for both modes, recomputed rather than toggled — whichever
        order they are armed and cleared in, Escape shadows the chat-list
        binding exactly while something is live."""
        composer = self.query_one("#composer", Composer)
        composer.armed = self._reply_to_id is not None or self._editing_id is not None

    def action_move_selection(self, delta: int) -> None:
        """Walk the conversation, oldest and newest being walls rather than
        wrap-arounds. Without a cursor the pane was merely tabbed into, so the
        arrows keep their usual scrolling job."""
        if self._selected_id is None:
            self.query_one("#messages", MessagePane).scroll_relative(
                y=delta, animate=False
            )
            return
        order = sorted(self._msg_items)
        index = order.index(self._selected_id) + delta
        self._select_message(order[max(0, min(len(order) - 1, index))])

    def action_reply_to_selection(self) -> None:
        if self._selected_id is None:
            return
        self._cancel_edit()  # answering and rewriting can't both be armed
        self._arm_reply(self._selected_id)
        self._select_message(None)
        self.query_one("#composer", Composer).focus()

    def action_edit_selection(self) -> None:
        """Telegram only lets you rewrite your own messages, so on anyone
        else's the key stays inert rather than arming something the send would
        reject."""
        item = self._msg_items.get(self._selected_id)
        if item is None or not item.out:
            return
        self._arm_reply(None)
        self._arm_edit(item.id)
        self._select_message(None)
        composer = self.query_one("#composer", Composer)
        composer.value = item.text
        composer.focus()
        # After the value, and after the focus: both move the cursor.
        composer.cursor_position = len(item.text)

    def action_cancel_selection(self) -> None:
        if self._selected_id is None:
            self.action_focus_chats()  # pane tabbed into: Esc still means "out"
            return
        self._select_message(None)
        self.query_one("#composer", Composer).focus()

    # -- Actions -------------------------------------------------------------

    def action_focus_chats(self) -> None:
        self.query_one("#chats", ChatList).focus()

    def action_search(self) -> None:
        from .search import ChatSearchScreen

        def handle(chat: ChatItem | None) -> None:
            if chat is not None:
                self._open_search_result(chat)

        self.app.push_screen(ChatSearchScreen(list(self.chats)), handle)

    def _open_search_result(self, chat: ChatItem) -> None:
        existing = self._find_chat(chat.id)
        if existing is None:
            # A contact or public chat not in the sidebar yet — add a row.
            self.chats.append(chat)
            self.run_worker(
                self._append_row(self.query_one("#chats", ChatList), chat),
                group="rows",
            )
            existing = chat
        self._open_chat(existing)

    def on_composer_focus_sidebar(self, event: Composer.FocusSidebar) -> None:
        self.action_focus_chats()

    def on_composer_scroll_request(self, event: Composer.ScrollRequest) -> None:
        container = self.query_one("#messages", VerticalScroll)
        if event.to_end:
            container.scroll_end(animate=False)
        else:
            # scroll_home lands at y=0, which also triggers NearTop and
            # backfills older history — Home keeps digging into the past.
            container.scroll_home(animate=False)

    def action_scroll_messages(self, direction: int) -> None:
        container = self.query_one("#messages", VerticalScroll)
        # 90% of a page, so the old top edge stays visible as the new bottom
        # (or vice versa) and the reader keeps their bearings.
        step = max(1, round(container.container_size.height * 0.9))
        if direction < 0 and container.scroll_y == 0:
            # Already at the top — PgUp asks for older history instead.
            self.post_message(MessagePane.NearTop())
            return
        container.scroll_relative(y=direction * step, animate=False)

    def action_refresh(self) -> None:
        self.run_worker(self._load_all_dialogs(), exclusive=True, group="dialogs")
        if self.current_chat_id is not None:
            self.run_worker(
                self._load_history(self.current_chat_id),
                exclusive=True,
                group="history",
            )
