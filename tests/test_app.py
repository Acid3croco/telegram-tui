"""Smoke tests: app boots, onboarding flow advances, models stay plain.

No network — everything before the api_hash step is pure UI.
"""

from __future__ import annotations

import pytest
from textual.widgets import Input, Static

from tgtui.app import TgTuiApp
from tgtui.screens.onboarding import OnboardingScreen


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))


async def test_fresh_start_shows_onboarding():
    app = TgTuiApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, OnboardingScreen)
        body = app.screen.query_one("#ob-body", Static)
        assert "my.telegram.org" in str(body.render())


async def test_onboarding_advances_to_api_id():
    app = TgTuiApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.screen.query_one("#ob-input", Input).has_focus
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen._step == "api_id"


async def test_api_id_rejects_non_numeric():
    app = TgTuiApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        for ch in "abc":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen._step == "api_id"
        status = app.screen.query_one("#ob-status", Static)
        assert "number" in str(status.render())


async def test_api_id_accepts_number_then_asks_hash():
    app = TgTuiApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        for ch in "12345":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen._step == "api_hash"


async def test_escape_steps_back():
    app = TgTuiApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")  # welcome -> api_id
        await pilot.pause()
        for ch in "12345":
            await pilot.press(ch)
        await pilot.press("enter")  # api_id -> api_hash
        await pilot.pause()
        assert app.screen._step == "api_hash"
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen._step == "api_id"
        await pilot.press("escape")  # api_id has no back step
        await pilot.pause()
        assert app.screen._step == "api_id"


def _bob_history():
    """A conversation longer than one page, with replies in it.

    Chat 1 is two hand-fed messages and stays that way — the backfill tests
    pin its exact pages — so quotes, jumps and both-directions loading need a
    chat with a real past to walk into.
    """
    from tgtui.models import MessageItem

    messages = [
        MessageItem(id=i, chat_id=2, sender="Bob", text=f"msg {i}", date=None)
        for i in range(1, 61)
    ]
    by_id = {m.id: m for m in messages}
    by_id[54].reply_to_id = 40  # the sender quoted an excerpt of it...
    by_id[54].reply_to_text = "an excerpt"  # ...which rides in the reply header
    by_id[56].reply_to_id = 5  # original pages away: one grouped lookup
    by_id[57].reply_to_id = 999  # no such message: the quote can't be resolved
    by_id[59].reply_to_id = 58  # original on the same page: free
    by_id[60].reply_to_id = 30  # same page again, with room to centre on
    return messages


class FakeService:
    """Stands in for TelegramService so ChatScreen is testable offline."""

    def __init__(self):
        self.on_message = None
        self.on_edit = None
        self.sent = []  # (chat_id, text, reply_to) per send
        self.edited = []  # (chat_id, message_id, text) per edit
        # (chat_id, limit, offset_id, add_offset) per history page, and the id
        # list of each grouped message lookup — the network budget, recorded.
        self.history_calls = []
        self.id_lookups = []
        self._bob = _bob_history()

    async def fetch_dialogs(self, limit=60):
        from tgtui.models import ChatItem

        return [
            ChatItem(id=1, title="Alice", last_message="hi", username="wonder_alice"),
            ChatItem(id=2, title="Bob"),
        ]

    async def search_contacts(self, query, limit=15):
        from tgtui.models import ChatItem

        if "carol" in query.lower():
            return [ChatItem(id=3, title="Carol", username="carol_x")]
        return []

    async def fetch_history(self, chat_id, limit=50, offset_id=0, add_offset=0):
        from dataclasses import replace

        from tgtui.models import MessageItem

        self.history_calls.append((chat_id, limit, offset_id, add_offset))
        if chat_id != 2:
            if offset_id == 0:
                return [
                    MessageItem(
                        id=100, chat_id=chat_id, sender="Alice", text="hello", date=None
                    )
                ]
            if offset_id == 100:
                return [
                    MessageItem(
                        id=99, chat_id=chat_id, sender="Alice", text="older", date=None
                    )
                ]
            return []
        # Bob is served the way Telegram serves history: a newest-first list,
        # a window opening just after offset_id, and add_offset sliding that
        # opening further into the past — so a negative one walks back towards
        # the present, and running off the top clamps instead of failing.
        newest_first = sorted(self._bob, key=lambda m: m.id, reverse=True)
        start = 0
        if offset_id:
            start = next(i for i, m in enumerate(newest_first) if m.id == offset_id) + 1
        start = max(0, start + add_offset)
        # Fresh copies: the screen fills a quote in on the item it is handed,
        # and a shared object would make the second read look like a cache.
        return [replace(m) for m in reversed(newest_first[start : start + limit])]

    async def fetch_messages(self, chat_id, ids):
        from dataclasses import replace

        self.id_lookups.append(list(ids))
        wanted = set(ids)
        return {m.id: replace(m) for m in self._bob if m.id in wanted}

    async def send(self, chat_id, text, reply_to=None):
        from tgtui.models import MessageItem

        self.sent.append((chat_id, text, reply_to))
        return MessageItem(
            id=99, chat_id=chat_id, sender="You", text=text, date=None, out=True
        )

    async def edit(self, chat_id, message_id, text):
        from tgtui.models import MessageItem

        self.edited.append((chat_id, message_id, text))
        return MessageItem(
            id=message_id,
            chat_id=chat_id,
            sender="You",
            text=text,
            date=None,
            out=True,
            edited=True,
        )

    async def catch_up(self):
        pass

    async def mark_read(self, chat_id):
        pass

    async def fetch_status(self, chat_id):
        from tgtui.models import PeerStatus

        return PeerStatus("online") if chat_id == 1 else None


def _chat_host():
    from pathlib import Path

    import tgtui
    from textual.app import App

    from tgtui.screens.chat import ChatScreen

    class Host(App):
        # The real app's stylesheet. Without it every message block collapses
        # to nothing — a Vertical defaults to `height: 1fr`, and it is `.msg`
        # that makes it `auto` — so nothing could be said about where the
        # message pane actually scrolled to.
        CSS_PATH = Path(tgtui.__file__).parent / "tgtui.tcss"

        def __init__(self):
            super().__init__()
            self.service = FakeService()

        def on_mount(self):
            self.push_screen(ChatScreen())

    return Host()


async def _open_first_chat(pilot):
    await pilot.pause()
    await pilot.press("enter")  # open highlighted chat
    await pilot.pause()


async def test_left_in_empty_composer_focuses_sidebar():
    from tgtui.screens.chat import ChatList, Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        assert isinstance(app.focused, Composer)
        await pilot.press("left")
        await pilot.pause()
        assert isinstance(app.focused, ChatList)


async def test_left_with_text_stays_in_composer():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("h", "i")
        await pilot.press("left")
        await pilot.pause()
        assert isinstance(app.focused, Composer)
        assert app.focused.text == "hi"


async def test_word_delete_keys_delete_the_word_behind_the_cursor():
    """Textual binds ctrl+backspace and alt+backspace to delete_right_word —
    forward, the opposite of every other editor. Terminals that deliver these
    keys distinctly must not eat the word ahead of the cursor."""
    from tgtui.screens.chat import Composer

    for key in ("ctrl+backspace", "alt+backspace", "ctrl+w"):
        app = _chat_host()
        async with app.run_test() as pilot:
            await _open_first_chat(pilot)
            composer = app.screen.query_one("#composer", Composer)
            composer.text = "alpha beta gamma"
            composer.move_cursor(composer.document.end)
            await pilot.press(key)
            await pilot.pause()
            assert composer.text == "alpha beta ", f"{key} deleted the wrong side"


async def test_half_typed_message_survives_a_trip_to_the_sidebar():
    """Textual selects the whole value on focus, so coming back to a composer
    holding text would arm the next keystroke to wipe it."""
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("s", "a", "l", "u", "t")
        composer = app.screen.query_one("#composer", Composer)
        assert composer.text == "salut"
        await pilot.press("escape")  # back to the chat list
        await pilot.pause()
        await pilot.press("enter")  # reopen the same chat
        await pilot.pause()
        assert composer.has_focus
        await pilot.press("!")
        await pilot.pause()
        assert composer.text == "salut!", "focus wiped the half-typed message"


async def test_home_end_in_empty_composer_scroll_chat():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("home")
        await pilot.pause()
        assert isinstance(app.focused, Composer)  # focus never leaves
        await pilot.press("end")
        await pilot.pause()
        assert isinstance(app.focused, Composer)
        # With text present, home/end edit instead of scrolling.
        await pilot.press("h", "i", "home")
        await pilot.pause()
        assert app.focused.cursor_location == (0, 0)


async def test_pgup_pgdn_scroll_without_stealing_focus():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("pageup")
        await pilot.press("pagedown")
        await pilot.pause()
        assert isinstance(app.focused, Composer)


async def test_right_in_sidebar_opens_selected_chat():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("right")
        await pilot.pause()
        assert isinstance(app.focused, Composer)
        assert app.screen.current_chat_id == 1


async def test_scroll_to_top_backfills_older_messages():
    from tgtui.screens.chat import MessagePane

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        screen = app.screen
        assert set(screen._msg_items) == {100}
        screen.post_message(MessagePane.NearTop())
        await pilot.pause()
        await pilot.pause()
        assert set(screen._msg_items) == {99, 100}
        # A second request finds nothing older and marks the chat exhausted.
        screen.post_message(MessagePane.NearTop())
        await pilot.pause()
        await pilot.pause()
        assert 1 in screen._history_exhausted


async def test_new_message_pill_toggles():
    from textual.widgets import Static

    from tgtui.screens.chat import MessagePane

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        screen = app.screen
        pill = screen.query_one("#new-msg-pill", Static)
        assert pill.has_class("hidden")
        screen._set_pill(True)
        assert not pill.has_class("hidden")
        screen.post_message(MessagePane.AtBottom())
        await pilot.pause()
        assert pill.has_class("hidden")


async def test_read_marks_upgrade_to_seen():
    from tgtui.models import MessageItem
    from tgtui.screens.chat import ChatScreen

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        screen = app.screen
        sent = MessageItem(
            id=50, chat_id=1, sender="You", text="yo", date=None, out=True
        )
        screen.post_message(ChatScreen.Incoming(sent))
        await pilot.pause()
        # Read marks live in the header widget, not the body — a message is
        # two widgets so a double-click can grab the text on its own.
        header = screen._msg_widgets[50].query_one(".msg-header", Static)
        assert "✓✓" not in str(header.render())
        screen.post_message(ChatScreen.ReadMark(chat_id=1, max_id=50))
        await pilot.pause()
        assert "✓✓" in str(header.render())


async def test_message_header_and_body_live_in_separate_widgets():
    """Textual's double-click selects the whole widget it lands on, so the
    sender line must not share a widget with the message text — otherwise
    grabbing the text always drags the pseudo and timestamp along."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        block = app.screen._msg_widgets[100]
        header = str(block.query_one(".msg-header", Static).render())
        body = str(block.query_one(".msg-body", Static).render())
        assert "Alice" in header
        assert body.strip() == "hello"
        assert "Alice" not in body


async def _arm_reply_to_newest(pilot):
    """Up picks the newest message, Right answers it."""
    await pilot.press("up")
    await pilot.pause()
    await pilot.press("right")
    await pilot.pause()


async def test_up_in_empty_composer_selects_the_newest_message():
    from tgtui.screens.chat import MessagePane

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("up")
        await pilot.pause()
        screen = app.screen
        assert screen._selected_id == 100
        assert screen._msg_widgets[100].has_class("selected")
        assert isinstance(app.focused, MessagePane)


async def test_up_with_text_leaves_the_composer_alone():
    """Only an empty composer hands Up to the message pane — otherwise Up is
    the Input's own business."""
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("h", "i", "up")
        await pilot.pause()
        assert isinstance(app.focused, Composer)
        assert app.focused.text == "hi"
        assert app.screen._selected_id is None


async def test_up_down_walk_the_selection_and_stop_at_both_ends():
    from tgtui.models import MessageItem
    from tgtui.screens.chat import ChatScreen

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        screen = app.screen
        screen.post_message(
            ChatScreen.Incoming(
                MessageItem(id=101, chat_id=1, sender="Alice", text="also", date=None)
            )
        )
        await pilot.pause()
        await pilot.press("up")
        await pilot.pause()
        assert screen._selected_id == 101  # newest first
        await pilot.press("up")
        await pilot.pause()
        assert screen._selected_id == 100
        assert not screen._msg_widgets[101].has_class("selected")
        await pilot.press("up")  # the oldest message is a wall, not a wrap
        await pilot.pause()
        assert screen._selected_id == 100
        await pilot.press("down")
        await pilot.pause()
        assert screen._selected_id == 101
        await pilot.press("down")  # and so is the newest
        await pilot.pause()
        assert screen._selected_id == 101


async def test_right_arms_the_reply_and_hands_focus_back():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _arm_reply_to_newest(pilot)
        screen = app.screen
        assert screen._reply_to_id == 100
        assert screen._msg_widgets[100].has_class("replying")
        # The cursor is gone, the border stays — that's the armed state.
        assert screen._selected_id is None
        assert not screen._msg_widgets[100].has_class("selected")
        assert isinstance(app.focused, Composer)


async def test_enter_sends_as_a_reply_then_disarms():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _arm_reply_to_newest(pilot)
        await pilot.press("y", "o", "enter")
        await pilot.pause()
        await pilot.pause()
        assert app.service.sent == [(1, "yo", 100)]
        assert app.screen._reply_to_id is None
        assert not app.screen._msg_widgets[100].has_class("replying")


async def test_send_without_a_reply_carries_no_target():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("y", "o", "enter")
        await pilot.pause()
        await pilot.pause()
        assert app.service.sent == [(1, "yo", None)]


async def test_escape_in_selection_mode_returns_to_the_composer_unarmed():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("up")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        screen = app.screen
        assert isinstance(app.focused, Composer)
        assert screen._selected_id is None
        assert screen._reply_to_id is None
        assert not screen._msg_widgets[100].has_class("selected")


async def test_escape_disarms_the_reply_before_it_leaves_the_chat():
    """Escape is the screen-wide 'back to the chat list' key; a live reply
    shadows it for exactly one press."""
    from tgtui.screens.chat import ChatList, Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _arm_reply_to_newest(pilot)
        await pilot.press("escape")
        await pilot.pause()
        screen = app.screen
        assert screen._reply_to_id is None
        assert not screen._msg_widgets[100].has_class("replying")
        assert isinstance(app.focused, Composer)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.focused, ChatList)


async def test_opening_another_chat_drops_the_armed_reply():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _arm_reply_to_newest(pilot)
        await pilot.press("left")  # empty composer: still straight to the list
        await pilot.pause()
        await pilot.press("down", "enter")  # open Bob
        await pilot.pause()
        assert app.screen.current_chat_id == 2
        assert app.screen._reply_to_id is None


async def _own_newest_message(pilot, text="mine"):
    """FakeService history is all incoming — editing needs one of yours."""
    from tgtui.models import MessageItem
    from tgtui.screens.chat import ChatScreen

    pilot.app.screen.post_message(
        ChatScreen.Incoming(
            MessageItem(id=101, chat_id=1, sender="You", text=text, date=None, out=True)
        )
    )
    await pilot.pause()


async def _edit_newest(pilot):
    """Up picks the newest message, Left rewrites it."""
    await pilot.press("up")
    await pilot.pause()
    await pilot.press("left")
    await pilot.pause()


async def test_left_on_your_own_message_opens_it_for_editing():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _own_newest_message(pilot, "typo heer")
        await _edit_newest(pilot)
        screen = app.screen
        assert screen._editing_id == 101
        assert screen._msg_widgets[101].has_class("editing")
        # Cursor at the end: the point of editing is to fix the tail.
        composer = screen.query_one("#composer", Composer)
        assert composer.has_focus
        assert composer.text == "typo heer"
        assert composer.cursor_location == composer.document.end
        # The cursor is gone, the gutter mark stays — that's the armed state.
        assert screen._selected_id is None


async def test_left_on_someone_elses_message_does_nothing():
    """Telegram would reject the edit, so the key never arms one."""
    from tgtui.screens.chat import Composer, MessagePane

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _edit_newest(pilot)  # message 100 is Alice's
        screen = app.screen
        assert screen._editing_id is None
        assert not screen._msg_widgets[100].has_class("editing")
        assert screen._selected_id == 100  # selection stays put
        assert isinstance(app.focused, MessagePane)
        assert screen.query_one("#composer", Composer).text == ""


async def test_enter_submits_the_edit_and_leaves_edit_mode():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _own_newest_message(pilot, "typo heer")
        await _edit_newest(pilot)
        await pilot.press("backspace", "backspace", "r", "e", "enter")
        await pilot.pause()
        await pilot.pause()
        assert app.service.edited == [(1, 101, "typo here")]
        assert app.service.sent == []  # an edit is never a new message
        screen = app.screen
        assert screen._editing_id is None
        assert not screen._msg_widgets[101].has_class("editing")
        body = screen._msg_widgets[101].query_one(".msg-body", Static)
        assert str(body.render()).strip() == "typo here"


async def test_escape_while_editing_clears_the_composer_and_stays_in_it():
    from tgtui.screens.chat import ChatList, Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _own_newest_message(pilot)
        await _edit_newest(pilot)
        await pilot.press("escape")
        await pilot.pause()
        screen = app.screen
        composer = screen.query_one("#composer", Composer)
        assert screen._editing_id is None
        assert not screen._msg_widgets[101].has_class("editing")
        assert composer.has_focus
        assert composer.text == ""
        # The shadow lasted exactly one press; Escape means "out" again.
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.focused, ChatList)


async def test_arming_a_reply_and_an_edit_cancel_each_other():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await _own_newest_message(pilot)
        await _edit_newest(pilot)
        # Ctrl+U first: Up only picks messages from an empty composer, and edit
        # mode fills it with the message being rewritten.
        await pilot.press("ctrl+u")
        await _arm_reply_to_newest(pilot)
        screen = app.screen
        assert screen._reply_to_id == 101
        assert screen._editing_id is None
        assert not screen._msg_widgets[101].has_class("editing")
        # The message's own text left in the composer would have been sent.
        assert screen.query_one("#composer", Composer).text == ""
        await _edit_newest(pilot)
        assert screen._editing_id == 101
        assert screen._reply_to_id is None
        assert not screen._msg_widgets[101].has_class("replying")


async def _open_bob(pilot):
    """Bob is the chat with a real history behind it (see _bob_history)."""
    await pilot.pause()
    await pilot.press("down", "enter")
    await pilot.pause()
    await pilot.pause()


def _quote_text(screen, msg_id):
    block = screen._msg_widgets[msg_id]
    assert block.quote is not None, f"message {msg_id} rendered no quote"
    return str(block.quote.render())


async def test_a_reply_renders_the_quoted_original_above_it():
    """The message being answered is drawn inside the reply's own block, so
    the gap between messages stays above the quote and nothing separates the
    quote from the answer."""
    from textual.widgets import Static

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        block = screen._msg_widgets[59]
        quoted = _quote_text(screen, 59)
        assert "Bob" in quoted  # the original's author
        assert "msg 58" in quoted  # the original's text
        # And it really is above the reply, in the same block.
        children = list(block.query(Static))
        assert children[0] is block.quote
        assert "msg 59" in str(block.query_one(".msg-body", Static).render())


async def test_a_message_that_is_not_a_reply_carries_no_quote():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        assert app.screen._msg_widgets[58].quote is None


async def test_a_reply_whose_original_is_gone_says_so():
    """Dropping the quote would make the reply look like it answers nothing;
    the placeholder is the honest rendering."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        assert "message unavailable" in _quote_text(app.screen, 57)


async def test_an_excerpt_quote_keeps_its_text_and_still_names_the_author():
    """A sender who quotes part of a message puts that excerpt in the reply
    header, where it costs nothing — but the header never says who wrote the
    original, so a half-filled quote still needs resolving."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        quoted = _quote_text(app.screen, 54)
        assert "Bob" in quoted  # the author, resolved from the page
        assert "an excerpt" in quoted  # what the sender actually quoted
        assert "msg 40" not in quoted  # not the whole original


async def test_a_page_of_quotes_costs_one_grouped_request():
    """Originals already on the page are free; the rest are looked up
    together, so a page of replies is one extra round trip, not one each."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        # 58 was on the same page as the reply quoting it — never asked for.
        assert app.service.id_lookups == [[5, 999]]


async def test_the_quote_is_its_own_selection_stop():
    """A reply is two stops: the quote it carries, then the reply itself."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        await pilot.press("up")
        await pilot.pause()
        assert screen._selected_row == (60, "message")
        assert screen._msg_widgets[60].has_class("selected")
        await pilot.press("up")
        await pilot.pause()
        assert screen._selected_row == (60, "quote")
        # The cursor is on the quote alone, not on the block carrying it.
        assert screen._msg_widgets[60].quote.has_class("selected")
        assert not screen._msg_widgets[60].has_class("selected")
        await pilot.press("up")
        await pilot.pause()
        assert screen._selected_row == (59, "message")
        await pilot.press("down", "down")
        await pilot.pause()
        assert screen._selected_row == (60, "message")


async def test_right_on_a_quote_answers_the_message_carrying_it():
    """The quote is part of how a reply is drawn, not a message of its own —
    so every key but Enter treats the two rows alike."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        await pilot.press("up", "up")  # the newest message, then its quote
        await pilot.pause()
        assert app.screen._selected_row == (60, "quote")
        await pilot.press("right")
        await pilot.pause()
        assert app.screen._reply_to_id == 60


def _assert_centred(screen, msg_id):
    """The point of a jump is the context around the message, so it lands in
    the middle of the pane rather than against an edge."""
    from tgtui.screens.chat import MessagePane

    pane = screen.query_one("#messages", MessagePane)
    middle = screen._msg_widgets[msg_id].virtual_region.center[1] - pane.scroll_y
    assert abs(middle - pane.scrollable_content_region.height / 2) <= 2


# Rows from the newest upwards: 60 and its quote, 59 and its quote, 58, 57
# and its quote, 56 — whose quote is the one pointing off the loaded page.
_UPS_TO_THE_OFF_PAGE_QUOTE = ["up"] * 9


def test_a_quoted_author_keeps_the_colour_it_has_everywhere_else():
    """Only the weight drops. Stripping the colour too made every quote look
    like it came from the same anonymous person."""
    from tgtui.models import MessageItem
    from tgtui.screens.chat import _render_quote

    theirs = _render_quote(
        MessageItem(
            id=2,
            chat_id=1,
            sender="You",
            text="ok",
            date=None,
            reply_to_id=1,
            reply_to_sender="Alice",
            reply_to_text="hello",
        )
    )
    assert theirs.spans[0].style == "cyan italic"
    assert theirs.spans[-1].style == "dim italic", "the quoted text stays back"

    mine = _render_quote(
        MessageItem(
            id=2,
            chat_id=1,
            sender="Alice",
            text="ok",
            date=None,
            reply_to_id=1,
            reply_to_sender="You",
            reply_to_text="hello",
            reply_to_out=True,
        )
    )
    assert mine.spans[0].style == "green italic"


async def test_a_jump_flashes_the_message_it_landed_on():
    """The glow is asserted before yielding to the loop: `pilot.press` waits
    for every pending message, so going through it would only ever show the
    fade already finished. The colour is asserted through the resolved style
    rather than the class name — a class that no rule matches would still be
    present, which is exactly how an earlier flash rendered nothing at all."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        pages = len(app.service.history_calls)
        await pilot.press("up", "up")  # the newest message, then its quote
        await pilot.pause()
        assert screen._selected_row == (60, "quote")
        screen.action_jump_to_original()
        assert screen._flashing_id == 30
        landed = screen._msg_widgets[30]
        assert landed.has_class("flash-out")
        assert landed.styles.background.a > 0
        # Message 30 was already on screen — a jump inside the page is free.
        assert len(app.service.history_calls) == pages


async def test_enter_on_a_quote_centres_the_original_and_the_glow_clears():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        await pilot.press("up", "up", "enter")
        await pilot.pause()
        _assert_centred(screen, 30)
        # The press outlasts the fade, so this is the far end of it: the
        # message is back to whatever the stylesheet says it should be.
        assert screen._flashing_id is None
        assert screen._msg_widgets[30].styles.background_tint.a == 0


async def test_enter_on_a_quote_loads_an_original_that_is_off_the_page():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        assert 5 not in screen._msg_widgets  # message 56's original
        await pilot.press(*_UPS_TO_THE_OFF_PAGE_QUOTE)
        await pilot.pause()
        assert screen._selected_row == (56, "quote")
        await pilot.press("enter")
        for _ in range(4):
            await pilot.pause()
        # A window was fetched AROUND the target, not merely before it.
        assert (2, 50, 5, -25) in app.service.history_calls
        assert 5 in screen._msg_widgets
        _assert_centred(screen, 5)


async def test_enter_on_a_message_row_jumps_nowhere():
    """Only a quote has an original to go to."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        await pilot.press("up")  # the newest message's own row
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen._flashing_id is None
        assert app.screen._at_live_edge


async def test_scrolling_down_after_a_jump_loads_newer_messages():
    """A jump strands the reader mid-history; the way back to the present is
    the bottom edge, one page per gesture."""
    from tgtui.screens.chat import MessagePane

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        await pilot.press(*_UPS_TO_THE_OFF_PAGE_QUOTE, "enter")
        for _ in range(4):
            await pilot.pause()
        assert not screen._at_live_edge
        assert max(screen._msg_items) == 29  # the jump window ends in the past
        pane = screen.query_one("#messages", MessagePane)
        offset = pane.scroll_y
        screen.post_message(MessagePane.AtBottom())
        for _ in range(3):
            await pilot.pause()
        assert max(screen._msg_items) == 60  # newer history arrived
        assert pane.scroll_y == offset  # and the view did not move under it
        # A second gesture finds nothing above: the pane is back at the
        # present and the bottom edge goes quiet.
        screen.post_message(MessagePane.AtBottom())
        for _ in range(3):
            await pilot.pause()
        assert screen._at_live_edge
        assert max(screen._msg_items) == 60


async def test_an_ordinary_chat_never_asks_for_newer_messages():
    """_load_history ends on a scroll_end, which announces the bottom on every
    single chat open — the live-edge flag is what stops that being an RPC."""
    from tgtui.screens.chat import MessagePane

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        screen = app.screen
        assert screen._at_live_edge
        pages = len(app.service.history_calls)
        screen.post_message(MessagePane.AtBottom())
        await pilot.pause()
        await pilot.pause()
        assert len(app.service.history_calls) == pages, (
            "a chat already at the newest message asked for newer ones"
        )


# -- Paging with a selection cursor ---------------------------------------


def _assert_on_screen(screen, msg_id):
    """The message is inside the pane's scroll window.

    Measured from the widget's own geometry against `scroll_y`, deliberately
    not through the screen's own visibility helper — a test that asked the
    code under test whether it was right would agree with any answer.
    """
    from tgtui.screens.chat import MessagePane

    pane = screen.query_one("#messages", MessagePane)
    block = screen._msg_widgets[msg_id].virtual_region
    top = pane.scroll_y
    bottom = top + pane.scrollable_content_region.height
    assert block.y < bottom and block.bottom > top, (
        f"message {msg_id} sits at {block.y}..{block.bottom}, window is {top}..{bottom}"
    )


async def test_pgup_moves_the_cursor_a_page_and_keeps_it_in_view():
    """Paging used to move the pane and leave the cursor where it was, so the
    next Up or Down teleported the view back to it."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        rows = screen._rows()
        await pilot.press("up")
        await pilot.pause()
        assert screen._selected_row == (60, "message")
        before = rows.index(screen._selected_row)
        await pilot.press("pageup")
        await pilot.pause()
        after = rows.index(screen._selected_row)
        assert after < before - 1, "PgUp left the cursor behind"
        _assert_on_screen(screen, screen._selected_id)
        # And the very next Up walks on from there instead of jumping back.
        await pilot.press("up")
        await pilot.pause()
        assert rows.index(screen._selected_row) == after - 1
        _assert_on_screen(screen, screen._selected_id)


async def test_pgdn_moves_the_cursor_a_page_and_keeps_it_in_view():
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        rows = screen._rows()
        await pilot.press("up")
        await pilot.press("pageup", "pageup")
        await pilot.pause()
        high = rows.index(screen._selected_row)
        await pilot.press("pagedown")
        await pilot.pause()
        back = rows.index(screen._selected_row)
        assert back > high + 1, "PgDn left the cursor behind"
        _assert_on_screen(screen, screen._selected_id)


async def test_paging_the_cursor_stops_at_both_ends():
    """The oldest and newest rows are walls, exactly as Up and Down make them
    — a page that ran off either end would wrap the conversation."""
    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        # No more history in either direction, so hitting an end is a wall and
        # nothing else: _at_live_edge already silences the bottom.
        screen._history_exhausted.add(2)
        rows = screen._rows()
        await pilot.press("up")
        await pilot.pause()
        for _ in range(30):
            await pilot.press("pageup")
        await pilot.pause()
        assert screen._selected_row == rows[0]
        _assert_on_screen(screen, screen._selected_id)
        for _ in range(30):
            await pilot.press("pagedown")
        await pilot.pause()
        assert screen._selected_row == rows[-1]
        _assert_on_screen(screen, screen._selected_id)


async def _two_message_chat(pilot):
    """Alice, plus one more message — a conversation far shorter than the
    pane.

    Nothing can scroll here, and that is the point: reaching an edge by
    scrolling announces it too, so a chat that fits on screen is the only
    place where the announcement can be pinned on the key press alone.
    """
    from tgtui.models import MessageItem
    from tgtui.screens.chat import ChatScreen, MessagePane

    await _open_first_chat(pilot)
    screen = pilot.app.screen
    screen.post_message(
        ChatScreen.Incoming(
            MessageItem(id=101, chat_id=1, sender="Alice", text="also", date=None)
        )
    )
    await pilot.pause()
    assert screen.query_one("#messages", MessagePane).max_scroll_y == 0
    return screen


async def test_pgup_on_the_oldest_row_still_asks_for_older_history():
    """The walls are where the history requests come from, and paging with a
    cursor no longer scrolls — so `scroll_y == 0` can't be what asks."""
    app = _chat_host()
    async with app.run_test() as pilot:
        screen = await _two_message_chat(pilot)
        await pilot.press("up", "up")  # 101, then 100 — the oldest row
        await pilot.pause()
        assert screen._selected_row == screen._rows()[0]
        pages = len(app.service.history_calls)
        await pilot.press("pageup")
        for _ in range(3):
            await pilot.pause()
        assert len(app.service.history_calls) == pages + 1
        assert (1, 50, 100, 0) in app.service.history_calls
        assert set(screen._msg_items) == {99, 100, 101}


async def test_pgdn_on_the_newest_row_still_asks_for_newer_history():
    """The mirror. Only a jump into the past leaves anything newer to fetch,
    hence the flag — see _load_newer."""
    app = _chat_host()
    async with app.run_test() as pilot:
        screen = await _two_message_chat(pilot)
        screen._at_live_edge = False  # as a jump into the past would leave it
        await pilot.press("up")  # 101 — the newest row
        await pilot.pause()
        assert screen._selected_row == screen._rows()[-1]
        pages = len(app.service.history_calls)
        await pilot.press("pagedown")
        for _ in range(3):
            await pilot.pause()
        assert len(app.service.history_calls) == pages + 1
        assert (1, 50, 101, -50) in app.service.history_calls


async def test_up_after_paging_selects_a_message_that_is_on_screen():
    """Without a cursor, PgUp is a plain scroll — and then Up must start
    selecting where the reader is looking, not drag them back to the newest
    message in the chat."""
    from tgtui.screens.chat import MessagePane

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_bob(pilot)
        screen = app.screen
        pane = screen.query_one("#messages", MessagePane)
        await pilot.press("pageup", "pageup")
        await pilot.pause()
        assert screen._selected_row is None
        offset = pane.scroll_y
        await pilot.press("up")
        await pilot.pause()
        assert screen._selected_id != max(screen._msg_items), (
            "Up jumped to the newest message and scrolled the reader away"
        )
        _assert_on_screen(screen, screen._selected_id)
        assert pane.scroll_y == offset, "entering selection moved the pane"


async def test_typing_hint_shows_in_header_and_clears_on_message():
    from textual.widgets import Static

    from tgtui.models import MessageItem
    from tgtui.screens.chat import ChatScreen

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        screen = app.screen
        screen.post_message(
            ChatScreen.Typing(chat_id=1, name="Alice", action="typing…")
        )
        await pilot.pause()
        header = screen.query_one("#chat-header", Static)
        assert "typing…" in str(header.render())
        incoming = MessageItem(
            id=60, chat_id=1, sender="Alice", text="here!", date=None
        )
        screen.post_message(ChatScreen.Incoming(incoming))
        await pilot.pause()
        # Typing gone; the presence line from FakeService.fetch_status is back.
        assert "typing…" not in str(header.render())
        assert "online" in str(header.render())


async def test_header_shows_title_and_presence():
    from textual.widgets import Static

    from tgtui.models import PeerStatus
    from tgtui.screens.chat import ChatScreen

    app = _chat_host()
    async with app.run_test() as pilot:
        await pilot.pause()
        header = app.screen.query_one("#chat-header", Static)
        assert header.has_class("hidden")  # no chat open yet
        await pilot.press("enter")
        await pilot.pause()
        assert not header.has_class("hidden")
        rendered = str(header.render())
        assert "Alice" in rendered
        assert "online" in rendered  # from FakeService.fetch_status
        # A live status update flips the subtitle.
        app.screen.post_message(
            ChatScreen.StatusChanged(chat_id=1, status=PeerStatus("recently"))
        )
        await pilot.pause()
        assert "last seen recently" in str(header.render())


def test_status_text_formats_telegram_style():
    from datetime import datetime, timedelta, timezone

    from tgtui.models import PeerStatus
    from tgtui.screens.chat import status_text

    assert status_text(None) == ""
    assert status_text(PeerStatus("online")) == "online"
    assert status_text(PeerStatus("bot")) == "bot"
    assert status_text(PeerStatus("recently")) == "last seen recently"
    assert status_text(PeerStatus("within_week")) == "last seen within a week"
    assert status_text(PeerStatus("within_month")) == "last seen within a month"
    assert status_text(PeerStatus("hidden")) == "last seen a long time ago"
    now = datetime.now(timezone.utc)
    assert status_text(PeerStatus("offline", when=now)) == "last seen just now"
    five_min = status_text(PeerStatus("offline", when=now - timedelta(minutes=5)))
    assert five_min == "last seen 5 minutes ago"
    last_year = status_text(PeerStatus("offline", when=now - timedelta(days=400)))
    assert last_year.startswith("last seen on ")


def test_match_score_word_prefix_and_username():
    from tgtui.models import ChatItem
    from tgtui.screens.search import match_score

    john = ChatItem(id=1, title="John Doe", username="johnny")
    assert match_score("", john) == 0  # empty query = recents view
    assert match_score("john d", john) is not None
    assert match_score("jo do", john) is not None  # word-prefix like Telegram
    assert match_score("doe", john) is not None
    assert match_score("@john", john) is not None
    assert match_score("@nope", john) is None
    assert match_score("zzz", john) is None
    heloise = ChatItem(id=2, title="Héloïse Dupré")
    assert match_score("helo", heloise) is not None  # accent folding
    assert match_score("dupre", heloise) is not None


async def test_ctrl_k_works_from_the_composer():
    from tgtui.screens.chat import Composer
    from tgtui.screens.search import ChatSearchScreen

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        assert isinstance(app.focused, Composer)
        await pilot.press("ctrl+k")
        await pilot.pause()
        assert isinstance(app.screen, ChatSearchScreen)


async def test_ctrl_k_search_jumps_to_chat():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+k")
        await pilot.pause()
        for ch in "bob":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen.current_chat_id == 2
        assert isinstance(app.focused, Composer)


async def test_ctrl_k_server_result_opens_new_chat():
    app = _chat_host()
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+k")
        await pilot.pause()
        for ch in "carol":
            await pilot.press(ch)
        await pilot.pause(0.6)  # let the debounced server search land
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen.current_chat_id == 3
        assert any(c.id == 3 for c in app.screen.chats)


def test_config_roundtrip(tmp_path, monkeypatch):
    from tgtui import paths

    assert paths.load_config() is None
    paths.save_config(12345, "abcdef0123456789abcdef0123456789")
    config = paths.load_config()
    assert config == {
        "api_id": 12345,
        "api_hash": "abcdef0123456789abcdef0123456789",
    }
    assert oct(paths.config_file().stat().st_mode & 0o777) == "0o600"


async def test_ctrl_j_breaks_the_line_and_enter_sends_it_all():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        composer = app.screen.query_one("#composer", Composer)
        await pilot.press("a", "ctrl+j", "b")
        await pilot.pause()
        assert composer.text == "a\nb"
        await pilot.press("enter")
        await pilot.pause()
        assert composer.text == "", "Enter did not send"
        assert app.service.sent[-1][1] == "a\nb"


async def test_composer_grows_with_its_lines_up_to_seven():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        composer = app.screen.query_one("#composer", Composer)
        assert composer.scrollable_content_region.height == 1
        for _ in range(3):
            await pilot.press("x", "ctrl+j")
        await pilot.pause()
        assert composer.scrollable_content_region.height == 4
        for _ in range(10):
            await pilot.press("x", "ctrl+j")
        await pilot.pause()
        assert composer.scrollable_content_region.height == 7
        # A single long line that wraps counts as the rows it occupies.
        composer.clear()
        await pilot.pause()
        assert composer.scrollable_content_region.height == 1
        composer.set_text("y" * (composer.wrap_width * 2 + 1))
        await pilot.pause()
        assert composer.scrollable_content_region.height == 3


async def test_cursor_rests_on_the_fourth_row_while_scrolling_a_long_draft():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        composer = app.screen.query_one("#composer", Composer)
        composer.set_text("\n".join(str(i) for i in range(20)))
        await pilot.pause()
        # At the bottom: the last rows stay put, the cursor is on the last one.
        assert composer.scroll_offset.y == 13
        composer.move_cursor((10, 0))
        await pilot.pause()
        assert composer.scroll_offset.y == 7, "cursor should sit 3 rows below the top"
        composer.move_cursor((9, 0))
        await pilot.pause()
        assert composer.scroll_offset.y == 6
        composer.move_cursor((1, 0))
        await pilot.pause()
        assert composer.scroll_offset.y == 0, "near the top the draft stops scrolling"


async def test_composer_refits_when_the_terminal_narrows():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test(size=(100, 24)) as pilot:
        await _open_first_chat(pilot)
        composer = app.screen.query_one("#composer", Composer)
        composer.set_text("z" * 120)
        await pilot.pause()
        before = composer.scrollable_content_region.height
        await pilot.resize_terminal(55, 24)
        await pilot.pause()
        await pilot.pause()
        assert composer.scrollable_content_region.height > before
        assert (
            composer.scrollable_content_region.height
            == composer.wrapped_document.height
        )
