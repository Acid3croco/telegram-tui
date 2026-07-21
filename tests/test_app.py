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
