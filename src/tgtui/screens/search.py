"""Ctrl+K palette: jump to any chat or contact, Telegram Desktop style.

Matches chat titles, contact names and @usernames with word-prefix logic
("jo do" finds "John Doe"). Local dialogs answer instantly; a debounced
server-side contacts.Search fills in contacts and public chats beyond the
sidebar. Enter opens the selected result.
"""

from __future__ import annotations

import unicodedata

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView

from ..models import ChatItem

SERVER_SEARCH_DEBOUNCE = 0.35
SERVER_SEARCH_MIN_CHARS = 2


def _fold(s: str) -> str:
    """Case- and accent-insensitive form, like tdesktop's name index —
    'helo' must find 'Héloïse'."""
    decomposed = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def match_score(query: str, chat: ChatItem) -> int | None:
    """Lower is better; None means no match. Empty query matches everything
    (recent-chats view, like Telegram Desktop's empty palette)."""
    q = _fold(query).strip()
    if not q:
        return 0
    username = _fold(chat.username)
    if q.startswith("@"):  # explicit username search
        q = q[1:]
        if not q:
            return 0
        return 1 if username.startswith(q) else None
    title = _fold(chat.title)
    if title.startswith(q):
        return 0
    words = title.split()
    tokens = q.split()
    if tokens and all(any(w.startswith(t) for w in words) for t in tokens):
        return 1
    if username.startswith(q):
        return 2
    if q in title:
        return 3
    if username and q in username:
        return 4
    return None


class SearchResult(ListItem):
    def __init__(self, label: Label, chat: ChatItem) -> None:
        super().__init__(label)
        self.chat = chat


class ChatSearchScreen(ModalScreen["ChatItem | None"]):
    """Returns the chosen ChatItem, or None if dismissed."""

    BINDINGS = [
        Binding("escape", "cancel", "Close", show=False),
        Binding("down", "move(1)", "Down", show=False),
        Binding("up", "move(-1)", "Up", show=False),
    ]

    def __init__(self, chats: list[ChatItem]) -> None:
        super().__init__()
        self._chats = chats
        self._server_results: list[ChatItem] = []
        self._results: list[ChatItem] = []
        self._debounce = None

    def compose(self) -> ComposeResult:
        with Vertical(id="search-box"):
            yield Input(
                placeholder="Search chats, contacts, @usernames…", id="search-input"
            )
            yield ListView(id="search-results")

    def on_mount(self) -> None:
        self.query_one("#search-input", Input).focus()
        self._refresh_results("")

    def _ranked(self, query: str) -> list[ChatItem]:
        seen: set[int] = set()
        scored: list[tuple[int, int, ChatItem]] = []
        # Local dialogs first (they carry recency order), then server extras.
        for order, chat in enumerate(self._chats + self._server_results):
            if chat.id in seen:
                continue
            score = match_score(query, chat)
            if score is not None:
                seen.add(chat.id)
                scored.append((score, order, chat))
        scored.sort(key=lambda s: (s[0], s[1]))
        return [chat for _, _, chat in scored[:30]]

    def _refresh_results(self, query: str) -> None:
        self._results = self._ranked(query)
        results = self.query_one("#search-results", ListView)
        results.clear()
        for chat in self._results:
            text = Text(chat.title, style="bold")
            if chat.username:
                text.append(f"  @{chat.username}", style="dim")
            results.append(SearchResult(Label(text), chat))
        if self._results:
            results.index = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        query = event.value
        self._refresh_results(query)
        if self._debounce is not None:
            self._debounce.stop()
            self._debounce = None
        if len(query.strip().lstrip("@")) >= SERVER_SEARCH_MIN_CHARS:
            self._debounce = self.set_timer(
                SERVER_SEARCH_DEBOUNCE, lambda: self._server_search(query)
            )

    def _server_search(self, query: str) -> None:
        self.run_worker(self._do_server_search(query), exclusive=True, group="search")

    async def _do_server_search(self, query: str) -> None:
        found = await self.app.service.search_contacts(query.lstrip("@"))
        current = self.query_one("#search-input", Input).value
        if current != query:  # user kept typing; results are stale
            return
        self._server_results = found
        self._refresh_results(current)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        results = self.query_one("#search-results", ListView)
        index = results.index if results.index is not None else 0
        if 0 <= index < len(self._results):
            self.dismiss(self._results[index])
        else:
            self.dismiss(None)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, SearchResult):
            self.dismiss(event.item.chat)

    def action_move(self, delta: int) -> None:
        results = self.query_one("#search-results", ListView)
        if not self._results:
            return
        index = results.index if results.index is not None else 0
        results.index = max(0, min(len(self._results) - 1, index + delta))

    def action_cancel(self) -> None:
        # Two-stage Esc like Telegram Desktop: clear the query first,
        # close the palette on the second press.
        box = self.query_one("#search-input", Input)
        if box.value:
            box.value = ""
        else:
            self.dismiss(None)
