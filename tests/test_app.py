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
            ChatItem(id=1, title="Alice", last_message="hi"),
            ChatItem(id=2, title="Bob"),
        ]

    async def fetch_history(self, chat_id, limit=50):
        from tgtui.models import MessageItem

        return [
            MessageItem(id=1, chat_id=chat_id, sender="Alice", text="hello", date=None)
        ]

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


async def test_pgup_pgdn_scroll_without_stealing_focus():
    from tgtui.screens.chat import Composer

    app = _chat_host()
    async with app.run_test() as pilot:
        await _open_first_chat(pilot)
        await pilot.press("pageup")
        await pilot.press("pagedown")
        await pilot.pause()
        assert isinstance(app.focused, Composer)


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
