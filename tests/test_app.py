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


class FakeService:
    """Stands in for TelegramService so ChatScreen is testable offline."""

    def __init__(self):
        self.on_message = None
        self.on_edit = None
        self.sent = []  # (chat_id, text, reply_to) per send
        self.edited = []  # (chat_id, message_id, text) per edit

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

    async def fetch_history(self, chat_id, limit=50, offset_id=0):
        from tgtui.models import MessageItem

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
    from textual.app import App

    from tgtui.screens.chat import ChatScreen

    class Host(App):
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
        assert app.focused.value == "hi"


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
            composer.value = "alpha beta gamma"
            composer.cursor_position = len(composer.value)
            await pilot.press(key)
            await pilot.pause()
            assert composer.value == "alpha beta ", f"{key} deleted the wrong side"


async def test_half_typed_message_survives_a_trip_to_the_sidebar():
    """Textual selects the whole value on focus, so coming back to a composer
    holding text would arm the next keystroke to wipe it."""
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("s", "a", "l", "u", "t")
        composer = app.screen.query_one("#composer", Composer)
        assert composer.value == "salut"
        await pilot.press("escape")  # back to the chat list
        await pilot.pause()
        await pilot.press("enter")  # reopen the same chat
        await pilot.pause()
        assert composer.has_focus
        await pilot.press("!")
        await pilot.pause()
        assert composer.value == "salut!", "focus wiped the half-typed message"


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
        assert app.focused.cursor_position == 0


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
        assert app.focused.value == "hi"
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
        assert composer.value == "typo heer"
        assert composer.cursor_position == len("typo heer")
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
        assert screen.query_one("#composer", Composer).value == ""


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
        assert composer.value == ""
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
        assert screen.query_one("#composer", Composer).value == ""
        await _edit_newest(pilot)
        assert screen._editing_id == 101
        assert screen._reply_to_id is None
        assert not screen._msg_widgets[101].has_class("replying")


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
