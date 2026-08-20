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
from textual.geometry import Offset
from textual.message import Message
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Footer, Header, Label, ListItem, ListView, Static, TextArea

from ..models import ChatItem, MessageItem, PeerStatus

SIDEBAR_PREVIEW_LEN = 34
# A quoted original is context, not conversation: enough to recognise the
# message, never enough to push the reply it belongs to off the screen.
QUOTE_PREVIEW_LEN = 120
# One page of history, in either direction. The jump window is centred on its
# target, so it spends half the page above and half below.
HISTORY_PAGE = 50

# Marks on a MessageBlock: where the Up/Down cursor sits, and which message
# the next Enter will answer or rewrite. Styled in tgtui.tcss.
SELECTED_CLASS = "selected"
REPLYING_CLASS = "replying"
EDITING_CLASS = "editing"

# The two kinds of selection stop. A reply contributes both: the quote it
# carries, then the reply itself.
QUOTE_ROW = "quote"
MESSAGE_ROW = "message"

# The glow that lands the eye after a jump. The colours live in the stylesheet;
# only the class names and the fade length are needed here.
FLASH_IN_CLASS = "flash-in"
FLASH_OUT_CLASS = "flash-out"
FLASH_SECONDS = 1.0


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


def _render_quote(item: MessageItem) -> Text:
    """The message a reply answers, shown directly above the reply itself.

    The author keeps the colour it has everywhere else, so you can tell at a
    glance whose message is being answered; only the weight drops to italic.
    The quoted text stays dim: it is context, not conversation, and must not
    compete with the reply's own header on the very next line. That text is
    collapsed to a single logical line and cut short — a quoted essay would
    otherwise bury the answer it belongs to.
    """
    if not item.quote_resolved:
        # Deleted, or too far back to reach from where the quote is being
        # rendered. Saying so beats dropping the quote: without it the reply
        # looks like it answers nothing at all.
        return Text("message unavailable", style="dim italic")
    body = item.reply_to_text.replace("\n", " ")
    if len(body) > QUOTE_PREVIEW_LEN:
        body = body[: QUOTE_PREVIEW_LEN - 1] + "…"
    # Plain Text again: the quoted author and text are Telegram-controlled.
    author_style = "green italic" if item.reply_to_out else "cyan italic"
    return Text.assemble(
        (item.reply_to_sender or "Unknown", author_style),
        "\n",
        (body, "dim italic"),
    )


class MessageBlock(Vertical):
    """One message, rendered as two widgets: the `sender  14:02  ✓✓` header
    and the body — plus, when the message answers another, a quote of that
    original above them both.

    The header and the body are deliberately separate. Textual's double-click
    selects the whole widget it lands on (`Widget._on_click`, `chain == 2`),
    so a single widget holding both would hand you the sender name, the
    timestamp and the read marks every time you tried to grab the text.

    The quote is a child of the block rather than a block of its own so that
    the one-line gap between messages (`.msg` margin) falls above the quote
    and nothing at all separates the quote from the reply carrying it: the
    two read as one unit, which is what they are.
    """

    def __init__(self, item: MessageItem, boundary: int | None = None) -> None:
        super().__init__(classes="msg out" if item.out else "msg")
        self.quote = (
            Static(_render_quote(item), classes="msg-quote") if item.is_reply else None
        )
        self._header = Static(_render_header(item, boundary), classes="msg-header")
        # Message bodies are appended as plain Text: a chat message containing
        # [bold] or ANSI escapes must never become terminal formatting.
        self._body = Static(Text(item.text), classes="msg-body")

    def compose(self) -> ComposeResult:
        if self.quote is not None:
            yield self.quote
        yield self._header
        yield self._body

    def update(self, item: MessageItem, boundary: int | None = None) -> None:
        # The quote is left alone: editing a message never moves the message
        # it answers, and quotes are resolved before their block is built.
        self._header.update(_render_header(item, boundary))
        self._body.update(Text(item.text))


class MessagePane(VerticalScroll):
    """Message scroller that announces when the user reaches the top or the
    bottom. Both edges load a page of history — older above, newer below —
    and the bottom one also hides the new-message pill.

    One page per gesture, and only on a gesture: the messages are fetched in
    response to the scroll that reached the edge, never ahead of it. A
    prefetch loop against Telegram's history limits is a flood-wait.

    It also holds focus during message selection. The cursor itself lives on
    the screen, which owns the message widgets — hence the `screen.` actions.
    """

    BINDINGS = [
        Binding("up", "screen.move_selection(-1)", "Older", show=False),
        Binding("down", "screen.move_selection(1)", "Newer", show=False),
        Binding("right", "screen.reply_to_selection", "Reply", show=False),
        Binding("left", "screen.edit_selection", "Edit", show=False),
        Binding("enter", "screen.jump_to_original", "Jump to original", show=False),
        Binding("escape", "screen.cancel_selection", "Back", show=False),
        # A focused ScrollableContainer binds these to its own page_up/
        # page_down, and a widget binding beats the screen's — so without
        # these two, paging in selection mode scrolled the pane and left the
        # cursor behind, which is the whole bug.
        Binding("pageup", "screen.scroll_messages(-1)", "Page up", show=False),
        Binding("pagedown", "screen.scroll_messages(1)", "Page down", show=False),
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


class Composer(TextArea):
    """The message input. Enter sends, Ctrl+J breaks the line. The box grows
    with its text up to MAX_LINES rows and then scrolls, keeping the cursor
    CURSOR_ROW rows from the top so a few lines of context show on each side.

    When empty, navigation keys act on the chat instead of the (nonexistent)
    text: Left returns to the chat list, Up starts picking a message to
    answer or edit, Home/End jump to the top/bottom of the conversation."""

    MAX_LINES = 7
    # Visual row the cursor rests on while scrolling through a long draft:
    # three lines above it, three below.
    CURSOR_ROW = 3

    BINDINGS = [
        # TextArea binds these to move the cursor a page; the draft is never
        # more than a few lines, so they keep scrolling the conversation.
        Binding("pageup", "screen.scroll_messages(-1)", "Scroll msgs", show=False),
        Binding("pagedown", "screen.scroll_messages(1)", "Scroll msgs", show=False),
    ]

    def __init__(self, **kwargs) -> None:
        super().__init__(soft_wrap=True, tab_behavior="focus", **kwargs)
        # Set by the screen. Escape is already the screen-wide "back to the
        # chat list" key; cancelling a reply or an edit has to shadow it, but
        # only for as long as there is one of them to cancel.
        self.armed = False

    class Submitted(Message):
        def __init__(self, composer: Composer, value: str) -> None:
            super().__init__()
            self.composer = composer
            self.value = value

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

    def clear(self) -> None:
        self.text = ""

    def set_text(self, text: str) -> None:
        """Replace the draft and park the cursor after it."""
        self.text = text
        self.move_cursor(self.document.end)

    async def _on_key(self, event: events.Key) -> None:
        # TextArea inserts a newline on Enter before any binding can run, so
        # both keys are settled here: Enter sends, Ctrl+J (the terminal's
        # literal newline) breaks the line.
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self, self.text))
            return
        if event.key == "ctrl+j":
            event.stop()
            event.prevent_default()
            start, end = self.selection
            self.replace("\n", start, end, maintain_selection_offset=False)
            return
        if event.key == "escape" and self.armed:
            event.stop()
            event.prevent_default()
            self.post_message(self.Disarm())
            return
        if not self.text and event.key in ("left", "up", "home", "end"):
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

    # -- Growing with the draft ----------------------------------------------

    def on_text_area_changed(self) -> None:
        self._fit_height()

    def _on_resize(self) -> None:
        # After TextArea has re-wrapped: a narrower box puts the same text
        # on more rows.
        super()._on_resize()
        self._fit_height()

    def _fit_height(self) -> None:
        # wrapped_document counts visual rows, so a single long line that
        # wraps grows the box just like a real line break does.
        rows = max(1, self.wrapped_document.height)
        self.styles.height = min(rows, self.MAX_LINES)

    def scroll_cursor_visible(
        self, center: bool = False, animate: bool = False
    ) -> Offset:
        """Keep the cursor CURSOR_ROW rows below the top edge. Near the ends
        of the draft the scroll clamps, so the cursor simply sits wherever
        the first or last row puts it."""
        self._recompute_cursor_offset()
        _, row = self._cursor_offset
        self.scroll_to(y=row - self.CURSOR_ROW, animate=False, force=True)
        return self.scroll_offset


class ChatScreen(Screen):
    BINDINGS = [
        Binding("escape", "focus_chats", "Chat list"),
        # priority=True: the composer's TextArea binds ctrl+k natively
        # (delete-to-end-of-line) and would otherwise swallow it.
        Binding("ctrl+k", "search", "Search", priority=True),
        Binding("r", "refresh", "Refresh"),
        # The composer re-binds PgUp/PgDn to these, so they work while typing.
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
        self._msg_widgets: dict[int, MessageBlock] = {}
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
        # The cursor is a ROW, not a message: a reply and the quote it carries
        # are two stops, and only the row tells them apart.
        self._selected_row: tuple[int, str] | None = None
        self._reply_to_id: int | None = None
        self._editing_id: int | None = None
        self._backfilling = False
        self._loading_newer = False
        self._history_exhausted: set[int] = set()  # chats with no older msgs
        # True while the newest message in the pane is the newest in the chat.
        # A chat opens that way; only a jump into the past clears it. It is
        # what keeps every ordinary scroll to the bottom from asking Telegram
        # for messages that cannot exist.
        self._at_live_edge = True
        # The message currently glowing after a jump (None = nothing).
        self._flashing_id: int | None = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            yield ChatList(id="chats")
            with Vertical(id="content"):
                yield Static("", id="chat-header", classes="hidden")
                yield MessagePane(id="messages")
                yield Static("↓ new messages ↓", id="new-msg-pill", classes="hidden")
                yield Composer(
                    placeholder="Type a message — Enter to send, Ctrl+J for a new line, Esc for chat list",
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
            self.query_one("#composer", Composer).focus()
            return
        self.current_chat_id = chat.id
        self._refresh_header()
        self.query_one("#composer", Composer).focus()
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
        self._select_row(None)
        self._arm_reply(None)
        self._cancel_edit()
        self._end_flash(self._flashing_id)
        self._msg_widgets.clear()
        self._msg_items.clear()
        self._boundary = None
        self._set_pill(False)
        self._loading_chat_id = chat_id
        self._live_buffer = []
        # A chat always opens on its newest page, so there is nothing newer to
        # go and get — whatever a previous jump left behind is history.
        self._at_live_edge = True
        try:
            messages = await self.app.service.fetch_history(chat_id, limit=HISTORY_PAGE)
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
        await self._resolve_quotes(chat_id, messages)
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
        self.run_worker(self._load_newer(), exclusive=True, group="backfill")

    def on_message_pane_near_top(self, event: MessagePane.NearTop) -> None:
        self.run_worker(self._load_older(), exclusive=True, group="backfill")

    def _new_blocks(self, items: list[MessageItem]) -> list[MessageBlock]:
        """Widgets for the items not already on screen, registered as built.

        Every page overlaps the one before it by the message it was offset
        from, and a jump window can land on top of anything, so dedup by id is
        the only thing keeping a message from being mounted twice.
        """
        widgets: list[MessageBlock] = []
        for item in items:
            if item.id in self._msg_widgets:
                continue
            widget = MessageBlock(item, self._boundary)
            self._msg_widgets[item.id] = widget
            self._msg_items[item.id] = item
            widgets.append(widget)
        return widgets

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
            older = await self.app.service.fetch_history(
                chat_id, limit=HISTORY_PAGE, offset_id=oldest
            )
            if chat_id != self.current_chat_id:
                return
            if not older:
                self._history_exhausted.add(chat_id)
                return
            await self._resolve_quotes(chat_id, older)
            container = self.query_one("#messages", VerticalScroll)
            widgets = self._new_blocks(older)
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

    async def _load_newer(self) -> None:
        """The page that follows the newest message on screen.

        Only ever reachable after a jump into the past: a chat opened normally
        already ends at the newest message, `_at_live_edge` says so, and this
        returns before spending anything. That flag is the whole reason the
        bottom edge can be wired up at all — `_load_history` ends on a
        `scroll_end`, which announces the bottom on every single chat open.
        """
        chat_id = self.current_chat_id
        if (
            self._at_live_edge
            or self._loading_newer
            or chat_id is None
            or self._loading_chat_id is not None
            or not self._msg_items
        ):
            return
        self._loading_newer = True
        try:
            newest = max(self._msg_items)
            # A negative add_offset walks the window back towards the present:
            # a page ENDING at the newest message held, rather than starting
            # there. The overlap of one message is what proves the two pages
            # are contiguous, and _new_blocks drops it.
            newer = await self.app.service.fetch_history(
                chat_id,
                limit=HISTORY_PAGE,
                offset_id=newest,
                add_offset=-HISTORY_PAGE,
            )
            if chat_id != self.current_chat_id:
                return
            await self._resolve_quotes(chat_id, newer)
            container = self.query_one("#messages", MessagePane)
            # Growing the pane downwards leaves scroll_y where it is, but the
            # reader was at the bottom and would now be looking at new content
            # they never scrolled to — pin the offset they actually chose.
            offset = container.scroll_y
            widgets = self._new_blocks(newer)
            if not widgets:
                # Nothing above what we hold: the pane has caught up with the
                # present, and the bottom edge goes quiet again.
                self._at_live_edge = True
                return
            await container.mount(*widgets)
            container.scroll_to(y=offset, animate=False)
        except FloodWaitError as exc:
            self.notify(
                f"Telegram rate limit — retry in {exc.seconds}s.", severity="warning"
            )
        except Exception as exc:
            self.notify(
                f"Could not load newer messages: {exc}",
                severity="error",
                markup=False,
            )
        finally:
            self._loading_newer = False

    # -- Jumping to a quoted original -----------------------------------------

    async def _jump_to(self, chat_id: int, target_id: int) -> None:
        """Rebuild the message pane around a message that isn't loaded.

        The window replaces what was on screen instead of being spliced onto
        it: the two ranges need not touch, and joining a distant page to the
        current one would draw a conversation with a silent hole in the
        middle. `_load_newer` is how the reader walks back to the present.
        """
        try:
            window = await self.app.service.fetch_history(
                chat_id,
                limit=HISTORY_PAGE,
                offset_id=target_id,
                # Half the page above the target, half below: the point of a
                # jump is the context around the message, not the message.
                add_offset=-(HISTORY_PAGE // 2),
            )
        except FloodWaitError as exc:
            self.notify(
                f"Telegram rate limit — retry in {exc.seconds}s.", severity="warning"
            )
            return
        except Exception as exc:
            self.notify(
                f"Could not load that message: {exc}", severity="error", markup=False
            )
            return
        if chat_id != self.current_chat_id or not window:
            return
        await self._resolve_quotes(chat_id, window)
        container = self.query_one("#messages", MessagePane)
        await container.remove_children()
        self._msg_widgets.clear()
        self._msg_items.clear()
        await container.mount(*self._new_blocks(window))
        # The pane no longer ends at the newest message, and no longer holds
        # the oldest one it once reached — both edges are live again.
        self._at_live_edge = False
        self._history_exhausted.discard(chat_id)
        self._restore_marks()
        self._update_read_marks()
        self._centre_and_flash(target_id)

    def _restore_marks(self) -> None:
        """A rebuilt pane is made of new widgets, and the armed reply or edit
        is still perfectly live — same chat, same message id. Only the mark
        went out with the widget it was painted on."""
        for msg_id, mark in (
            (self._reply_to_id, REPLYING_CLASS),
            (self._editing_id, EDITING_CLASS),
        ):
            widget = self._msg_widgets.get(msg_id)
            if widget is not None:
                widget.add_class(mark)

    def _centre_and_flash(self, msg_id: int) -> None:
        """Land the reader's eye on a message they jumped to.

        The jump is instant — nothing moves to say where it went — so the
        message goes in the MIDDLE of the pane, with context above and below,
        and then glows for a second.
        """
        widget = self._msg_widgets.get(msg_id)
        if widget is None:
            return
        container = self.query_one("#messages", MessagePane)
        # Freshly mounted widgets have no geometry until the next layout pass,
        # and centring on a zero-height region scrolls nowhere.
        self.call_after_refresh(
            lambda: container.scroll_to_widget(widget, center=True, animate=False)
        )
        self._flash(msg_id)

    def _flash(self, msg_id: int) -> None:
        """Fade the glow out rather than blinking it off — a fade is what the
        eye follows.

        Two classes, not an animated style: the colour has to arrive with no
        transition in scope and leave with one, and Textual reads `transition`
        from the styles in force AFTER the change. An animated
        `background_tint` was the obvious route and rendered nothing at all in
        a real terminal, which only a tmux run caught."""
        self._end_flash(self._flashing_id)
        widget = self._msg_widgets.get(msg_id)
        if widget is None:
            return
        self._flashing_id = msg_id
        widget.add_class(FLASH_IN_CLASS)
        widget.add_class(FLASH_OUT_CLASS)
        widget.remove_class(FLASH_IN_CLASS)
        self.set_timer(FLASH_SECONDS, lambda: self._end_flash(msg_id))

    def _end_flash(self, msg_id: int | None) -> None:
        """Hand the message back to the stylesheet. Keyed by id so a flash
        that finishes after the next one started can't put it out."""
        if msg_id is None:
            return
        widget = self._msg_widgets.get(msg_id)
        if widget is not None:
            widget.remove_class(FLASH_IN_CLASS)
            widget.remove_class(FLASH_OUT_CLASS)
        if self._flashing_id == msg_id:
            self._flashing_id = None

    # -- Resolving the quoted original ----------------------------------------

    @staticmethod
    def _quote_missing(item: MessageItem) -> bool:
        """A quote wants both halves.

        `quote_text` fills the text in for free when the sender picked out an
        excerpt, but it never names the author — so "we have something to
        show" (`quote_resolved`) is not the same question as "is there still
        anything worth looking up".
        """
        return item.is_reply and not (item.reply_to_sender and item.reply_to_text)

    @staticmethod
    def _apply_quote(item: MessageItem, original: MessageItem) -> None:
        # An excerpt the sender picked out of the original beats the whole of
        # it — that is what Telegram itself shows — and it arrived free in the
        # reply header, so whatever is already there wins.
        item.reply_to_sender = item.reply_to_sender or original.sender
        item.reply_to_text = item.reply_to_text or original.text
        item.reply_to_out = original.out

    def _resolve_quote_from_screen(self, item: MessageItem) -> None:
        """Quote resolution for the event path: cache-only, always.

        The invariant that an update never touches the network is absolute, so
        a live reply to something scrolled out of reach shows the placeholder
        rather than buying its original.
        """
        if not self._quote_missing(item):
            return
        original = self._msg_items.get(item.reply_to_id)
        if original is not None:
            self._apply_quote(item, original)

    async def _resolve_quotes(self, chat_id: int, items: list[MessageItem]) -> None:
        """Fill in the quoted original for every reply in a batch.

        Free sources first — the messages already on screen, then the rest of
        this very page — and only what is still missing goes to Telegram, as
        ONE grouped request for the whole page rather than one per reply.

        Batch contexts only: opening a chat, a page of backfill, a jump. Each
        is an explicit gesture the user made, and each spends at most one
        extra round trip on top of the history fetch it follows.
        """
        known = dict(self._msg_items)
        known.update({item.id: item for item in items})
        missing: set[int] = set()
        for item in items:
            if not self._quote_missing(item):
                continue
            original = known.get(item.reply_to_id)
            if original is not None:
                self._apply_quote(item, original)
            else:
                missing.add(item.reply_to_id)
        if not missing:
            return
        try:
            found = await self.app.service.fetch_messages(chat_id, sorted(missing))
        except Exception:
            # Deliberately silent: the quote block already says the original
            # is unavailable, and a popup per unreachable quote would bury the
            # conversation the user came for.
            return
        for item in items:
            if self._quote_missing(item) and item.reply_to_id in found:
                self._apply_quote(item, found[item.reply_to_id])

    # -- Messages ------------------------------------------------------------

    def _append_message(self, item: MessageItem) -> None:
        if item.id in self._msg_widgets:
            return
        # Last chance to give the block a quote to render, and the only one a
        # live message gets — batches have already paid for theirs.
        self._resolve_quote_from_screen(item)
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
            if not self._at_live_edge:
                # A jump left the pane somewhere in the past. This message
                # belongs at the end of the conversation, not glued to the
                # page on screen — the pill announces it, and scrolling down
                # fetches the pages in between so it lands where it belongs.
                self._set_pill(True)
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

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        if self.current_chat_id is None:
            self.notify("Select a chat first (Esc, then Enter on a chat).")
            return
        event.composer.clear()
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
        composer = self.query_one("#composer", Composer)
        if not composer.text:  # don't clobber text typed since the failure
            composer.set_text(text)

    # -- Selecting a message to reply to or edit ------------------------------

    def on_composer_select_messages(self, event: Composer.SelectMessages) -> None:
        if not self._msg_items:
            return
        self._select_row(self._entry_row())
        self.query_one("#messages", MessagePane).focus()

    def on_composer_disarm(self, event: Composer.Disarm) -> None:
        self._cancel_edit()
        self._arm_reply(None)

    @property
    def _selected_id(self) -> int | None:
        """The message the cursor is on.

        A quote belongs to the reply that carries it, so both of a reply's
        rows answer with the same id and every action but Enter can go on
        being written in terms of messages.
        """
        return None if self._selected_row is None else self._selected_row[0]

    def _rows(self) -> list[tuple[int, str]]:
        """Every selection stop, oldest first.

        A reply contributes two: the quote it carries, then the reply itself.
        The quote is a stop of its own because Enter there means something no
        other row means — go to the message being answered.
        """
        rows: list[tuple[int, str]] = []
        for msg_id in sorted(self._msg_items):
            if self._msg_items[msg_id].is_reply:
                rows.append((msg_id, QUOTE_ROW))
            rows.append((msg_id, MESSAGE_ROW))
        return rows

    def _row_widget(self, row: tuple[int, str] | None) -> Widget | None:
        """The widget a row highlights: the quote alone, or the whole block."""
        if row is None:
            return None
        block = self._msg_widgets.get(row[0])
        if block is None:
            return None
        return block.quote if row[1] == QUOTE_ROW else block

    def _visible_rows(self) -> list[tuple[int, str]]:
        """The selection stops the reader can actually see, oldest first.

        Geometry, not bookkeeping: a row counts when the widget drawing it
        overlaps the pane's scroll window. Screen coordinates are what makes
        that one comparison for both kinds of stop — a quote is nested inside
        the block carrying it, so its `virtual_region` is measured against
        that block rather than against the pane, while `region` is absolute
        for both. A widget mounted moments ago has no region yet and simply
        doesn't count; every caller has an answer for an empty list.
        """
        pane = self.query_one("#messages", MessagePane)
        window = pane.scrollable_content_region
        rows: list[tuple[int, str]] = []
        for row in self._rows():
            widget = self._row_widget(row)
            if widget is None:
                continue
            region = widget.region
            if region.height and region.y < window.bottom and region.bottom > window.y:
                rows.append(row)
        return rows

    def _entry_row(self) -> tuple[int, str]:
        """Where Up from the composer starts selecting.

        The last row the reader can SEE, which after a page or two into the
        past is emphatically not the newest message in the chat. Landing on
        the newest one would scroll the conversation back to the present and
        throw away the very paging that got them here.

        Whole rows first: a row half off the bottom edge is one `_select_row`
        would scroll into view, and entering selection mode has no business
        moving the pane at all.
        """
        pane = self.query_one("#messages", MessagePane)
        window = pane.scrollable_content_region
        visible = self._visible_rows()
        for row in reversed(visible):
            region = self._row_widget(row).region
            if window.y <= region.y and region.bottom <= window.bottom:
                return row
        if visible:
            return visible[-1]
        # No geometry yet (nothing laid out): the newest message is the only
        # honest guess, and it is where the pane already sits.
        return (max(self._msg_items), MESSAGE_ROW)

    def _select_row(self, row: tuple[int, str] | None) -> None:
        pane = self.query_one("#messages", MessagePane)
        previous = self._row_widget(self._selected_row)
        if previous is not None:
            previous.remove_class(SELECTED_CLASS)
        self._selected_row = row
        widget = self._row_widget(row)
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
        self.query_one("#composer", Composer).clear()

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
        if self._selected_row is None:
            self.query_one("#messages", MessagePane).scroll_relative(
                y=delta, animate=False
            )
            return
        rows = self._rows()
        index = rows.index(self._selected_row) + delta
        self._select_row(rows[max(0, min(len(rows) - 1, index))])

    def _page_selection(self, direction: int) -> None:
        """PgUp/PgDn while a cursor exists: a page of ROWS, not of lines.

        Scrolling the pane out from under the cursor is what stranded it —
        the next Up or Down then yanked the view back to wherever it had been
        left. So the cursor is what moves, and `_select_row` makes the pane
        follow it.

        The ends stay walls, and reaching one is the gesture that asks for
        more history: that is what a scroll to the top or the bottom already
        means, and PgUp on the oldest row must go on meaning it.
        """
        rows = self._rows()
        index = rows.index(self._selected_row)
        if direction < 0 and index == 0:
            self.post_message(MessagePane.NearTop())
            return
        if direction > 0 and index == len(rows) - 1:
            self.post_message(MessagePane.AtBottom())
            return
        # One row of overlap, for the same reason the scroll keeps 10% of the
        # page: the row the eye was on is still there afterwards.
        step = max(1, len(self._visible_rows()) - 1)
        index = max(0, min(len(rows) - 1, index + direction * step))
        self._select_row(rows[index])

    def action_reply_to_selection(self) -> None:
        """A quote row answers the message carrying it, exactly as its own row
        does: the quote is part of how that reply is drawn, not a message of
        its own, and only Enter tells the two rows apart."""
        if self._selected_id is None:
            return
        self._cancel_edit()  # answering and rewriting can't both be armed
        self._arm_reply(self._selected_id)
        self._select_row(None)
        self.query_one("#composer", Composer).focus()

    def action_edit_selection(self) -> None:
        """Telegram only lets you rewrite your own messages, so on anyone
        else's the key stays inert rather than arming something the send would
        reject. A quote row rewrites its carrier, like Right answers it."""
        item = self._msg_items.get(self._selected_id)
        if item is None or not item.out:
            return
        self._arm_reply(None)
        self._arm_edit(item.id)
        self._select_row(None)
        composer = self.query_one("#composer", Composer)
        composer.focus()
        composer.set_text(item.text)

    def action_jump_to_original(self) -> None:
        """Enter on a quote goes to the message being answered.

        On any other row there is nothing to jump to, so the key stays inert
        rather than inventing a destination. Selection ends either way: the
        reader asked to go and read, and the flash is what marks the spot from
        here on.
        """
        row = self._selected_row
        if row is None or row[1] != QUOTE_ROW:
            return
        item = self._msg_items.get(row[0])
        chat_id = self.current_chat_id
        if item is None or item.reply_to_id is None or chat_id is None:
            return
        target = item.reply_to_id
        self._select_row(None)
        self.query_one("#composer", Composer).focus()
        if target in self._msg_widgets:
            self._centre_and_flash(target)  # already on screen: no network
            return
        self.run_worker(self._jump_to(chat_id, target), exclusive=True, group="history")

    def action_cancel_selection(self) -> None:
        if self._selected_row is None:
            self.action_focus_chats()  # pane tabbed into: Esc still means "out"
            return
        self._select_row(None)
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
        if self._selected_row is not None:
            # The selection must never end up where the reader can't see it:
            # with a cursor on screen, paging moves the cursor and the pane
            # follows. Without one there is nothing to keep in view.
            self._page_selection(direction)
            return
        container = self.query_one("#messages", MessagePane)
        # 90% of a page, so the old top edge stays visible as the new bottom
        # (or vice versa) and the reader keeps their bearings.
        step = max(1, round(container.container_size.height * 0.9))
        if direction < 0 and container.scroll_y == 0:
            # Already at the top — PgUp asks for older history instead.
            self.post_message(MessagePane.NearTop())
            return
        if direction > 0 and container.at_bottom:
            # And its mirror: at the bottom, PgDn asks for newer history —
            # which only exists to fetch once a jump has left the pane behind.
            self.post_message(MessagePane.AtBottom())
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
