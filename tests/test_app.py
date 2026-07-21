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

    async def send(self, chat_id, text):
        from tgtui.models import MessageItem

        return MessageItem(
            id=99, chat_id=chat_id, sender="You", text=text, date=None, out=True
        )

    async def catch_up(self):
        pass

    async def mark_read(self, chat_id):
        pass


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


async def test_unread_chat_row_gets_red_class():
    from tgtui.models import MessageItem
    from tgtui.screens.chat import ChatScreen

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)  # chat 1 is current
        screen = app.screen
        assert not screen._rows[2].has_class("-unread")
        incoming = MessageItem(id=70, chat_id=2, sender="Bob", text="ping", date=None)
        screen.post_message(ChatScreen.Incoming(incoming))
        await pilot.pause()
        assert screen._rows[2].has_class("-unread")
        # Opening the chat clears the unread state and the class.
        screen._open_chat(screen._find_chat(2))
        await pilot.pause()
        await pilot.pause()
        assert not screen._rows[2].has_class("-unread")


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
        assert "✓✓" not in str(screen._msg_widgets[50].render())
        screen.post_message(ChatScreen.ReadMark(chat_id=1, max_id=50))
        await pilot.pause()
        assert "✓✓" in str(screen._msg_widgets[50].render())


async def test_typing_hint_shows_and_clears_on_message():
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
        assert "typing…" in str(screen.query_one("#activity", Static).render())
        incoming = MessageItem(
            id=60, chat_id=1, sender="Alice", text="here!", date=None
        )
        screen.post_message(ChatScreen.Incoming(incoming))
        await pilot.pause()
        assert str(screen.query_one("#activity", Static).render()) == ""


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
