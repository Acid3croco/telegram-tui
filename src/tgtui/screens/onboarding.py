"""First-run onboarding: explain API credentials, then walk through login.

One input, one step at a time. Telegram errors are state transitions here,
never crashes: a wrong code re-prompts, an expired code goes back to the phone
step, a 2FA account gets a password step, and a flood-wait locks the input
behind a visible countdown. Esc steps backward; credentials are only persisted
once Telegram has actually accepted them (at the send-code step).
"""

from __future__ import annotations

from rich.text import Text
from telethon.errors import (
    ApiIdInvalidError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    PhoneNumberUnoccupiedError,
    SessionPasswordNeededError,
)
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Footer, Input, Static

from ..paths import save_config

WELCOME_TEXT = """\
Welcome to tgtui — Telegram in your terminal, keyboard only.

To connect, tgtui needs your own Telegram API credentials
(every user must create their own — they are free):

  1. Open https://my.telegram.org and log in with your phone number
  2. Click "API development tools"
  3. Create an app (any name works)
  4. Keep the api_id and api_hash shown — you'll enter them next

Two things to know:

  • Use an established Telegram account. Brand-new accounts logging in
    through third-party clients are frequently banned by Telegram.
  • Your credentials and login session are stored only on this machine,
    with owner-only file permissions. The session file grants full
    account access — never share or commit it.

Press Enter to continue. Esc goes back a step at any point."""

STEPS = {
    "welcome": {
        "body": WELCOME_TEXT,
        "placeholder": "Press Enter to continue",
        "password": False,
        "back": None,
    },
    "api_id": {
        "body": "Enter your api_id (a number, from my.telegram.org):",
        "placeholder": "api_id",
        "password": False,
        "back": None,
    },
    "api_hash": {
        "body": "Enter your api_hash (a 32-character string):",
        "placeholder": "api_hash",
        "password": False,
        "back": "api_id",
    },
    "phone": {
        "body": (
            "Enter your phone number in international format,\n"
            "e.g. +33612345678:"
        ),
        "placeholder": "+33612345678",
        "password": False,
        "back": "api_hash",
    },
    "code": {
        "body": (
            "Telegram sent you a login code (check your Telegram app,\n"
            "or SMS if you have no active session). Enter it:"
        ),
        "placeholder": "12345",
        "password": False,
        "back": "phone",
    },
    "password": {
        "body": "This account has two-step verification. Enter your password:",
        "placeholder": "2FA password",
        "password": True,
        "back": "phone",
    },
}


class OnboardingScreen(Screen):
    BINDINGS = [Binding("escape", "back", "Back")]

    def __init__(self, start_at: str = "welcome", error: str = "") -> None:
        super().__init__()
        self._step = start_at
        self._initial_error = error
        self._busy = False
        self._api_id: int | None = None
        self._pending_creds: tuple[int, str] | None = None
        self._flood_timer = None
        self._flood_remaining = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="onboarding"):
            yield Static("tgtui setup", id="ob-title")
            yield Static("", id="ob-body")
            yield Input(id="ob-input")
            yield Static("", id="ob-status")
        yield Footer()

    def on_mount(self) -> None:
        self._show_step(self._step, error=self._initial_error)

    def _show_step(self, step: str, error: str = "", status: str = "") -> None:
        self._cancel_flood()
        self._step = step
        spec = STEPS[step]
        self.query_one("#ob-body", Static).update(spec["body"])
        box = self.query_one("#ob-input", Input)
        box.value = ""
        box.placeholder = spec["placeholder"]
        box.password = spec["password"]
        box.disabled = False
        box.focus()
        self._set_status(error or status, is_error=bool(error))

    def _set_status(self, text: str, is_error: bool = False) -> None:
        status = self.query_one("#ob-status", Static)
        # Plain Text: exception messages must never be parsed as markup.
        status.update(Text(text))
        status.set_class(is_error, "error")

    def _set_busy(self, busy: bool, status: str = "") -> None:
        self._busy = busy
        self.query_one("#ob-input", Input).disabled = busy
        if status:
            self._set_status(status)

    # -- Flood-wait countdown ------------------------------------------------

    def _start_flood_wait(self, step: str, seconds: int) -> None:
        """Lock the input behind a countdown — resubmitting during an active
        flood wait is how Telegram extends the penalty."""
        self._show_step(step)
        self.query_one("#ob-input", Input).disabled = True
        self._flood_remaining = max(int(seconds), 1)
        self._update_flood_status()
        self._flood_timer = self.set_interval(1, self._tick_flood)

    def _tick_flood(self) -> None:
        self._flood_remaining -= 1
        if self._flood_remaining <= 0:
            self._show_step(self._step, status="You can try again now.")
        else:
            self._update_flood_status()

    def _update_flood_status(self) -> None:
        minutes, seconds = divmod(self._flood_remaining, 60)
        self._set_status(
            f"Rate limited by Telegram — you can retry in {minutes}:{seconds:02d}.",
            is_error=True,
        )

    def _cancel_flood(self) -> None:
        if self._flood_timer is not None:
            self._flood_timer.stop()
            self._flood_timer = None

    # -- Step transitions ----------------------------------------------------

    def action_back(self) -> None:
        if self._busy:
            return
        back = STEPS[self._step]["back"]
        if back is not None:
            self._show_step(back)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if self._busy:
            return
        # 2FA passwords may legitimately contain leading/trailing spaces.
        value = event.value if self._step == "password" else event.value.strip()
        self.run_worker(self._advance(value), exclusive=True)

    async def _advance(self, value: str) -> None:
        step = self._step
        if step == "welcome":
            self._show_step("api_id")
        elif step == "api_id":
            if not value.isdigit():
                self._set_status("api_id must be a number.", is_error=True)
                return
            self._api_id = int(value)
            self._show_step("api_hash")
        elif step == "api_hash":
            if len(value) < 8:
                self._set_status("That doesn't look like an api_hash.", is_error=True)
                return
            await self._try_connect(self._api_id, value)
        elif step == "phone":
            await self._try_send_code(value)
        elif step == "code":
            await self._try_sign_in_code(value)
        elif step == "password":
            await self._try_sign_in_password(value)

    async def _try_connect(self, api_id: int, api_hash: str) -> None:
        service = self.app.service
        self._set_busy(True, "Connecting to Telegram…")
        try:
            await service.connect(api_id, api_hash)
        except Exception as exc:
            self._set_busy(False)
            self._show_step("api_id", error=f"Could not connect: {exc}")
            return
        try:
            authorized = await service.is_authorized()
        except Exception:
            authorized = False
        self._set_busy(False)
        if authorized:
            # A valid session already exists (e.g. config was deleted but the
            # session file survived) — no need to log in again.
            save_config(api_id, api_hash)
            self._finish()
            return
        # Not saved yet: Telegram only validates credentials at the first real
        # request (send_code). Persisting now could store a typo'd pair.
        self._pending_creds = (api_id, api_hash)
        self._show_step("phone")

    async def _try_send_code(self, phone: str) -> None:
        service = self.app.service
        self._set_busy(True, "Requesting login code…")
        try:
            await service.send_code(phone)
        except PhoneNumberInvalidError:
            self._set_busy(False)
            self._show_step("phone", error="Telegram rejected that phone number.")
            return
        except ApiIdInvalidError:
            self._set_busy(False)
            self._show_step("api_id", error="Telegram rejected these API credentials.")
            return
        except FloodWaitError as exc:
            self._set_busy(False)
            self._start_flood_wait("phone", exc.seconds)
            return
        except Exception as exc:
            self._set_busy(False)
            self._show_step("phone", error=f"Failed to send code: {exc}")
            return
        self._set_busy(False)
        if self._pending_creds is not None:
            save_config(*self._pending_creds)
            self._pending_creds = None
        self._show_step("code")

    async def _try_sign_in_code(self, code: str) -> None:
        service = self.app.service
        self._set_busy(True, "Signing in…")
        try:
            await service.sign_in_code(code)
        except SessionPasswordNeededError:
            self._set_busy(False)
            self._show_step("password")
            return
        except PhoneCodeInvalidError:
            self._set_busy(False)
            self._show_step("code", error="Wrong code, try again.")
            return
        except PhoneCodeExpiredError:
            self._set_busy(False)
            self._show_step("phone", error="Code expired — request a new one.")
            return
        except PhoneNumberUnoccupiedError:
            self._set_busy(False)
            self._show_step(
                "phone",
                error=(
                    "No Telegram account exists for that number. Create one "
                    "in an official Telegram app first, then come back."
                ),
            )
            return
        except FloodWaitError as exc:
            self._set_busy(False)
            self._start_flood_wait("code", exc.seconds)
            return
        except Exception as exc:
            self._set_busy(False)
            self._show_step("code", error=f"Sign-in failed: {exc}")
            return
        self._set_busy(False)
        self._finish()

    async def _try_sign_in_password(self, password: str) -> None:
        service = self.app.service
        self._set_busy(True, "Checking password…")
        try:
            await service.sign_in_password(password)
        except PasswordHashInvalidError:
            self._set_busy(False)
            self._show_step("password", error="Wrong password, try again.")
            return
        except FloodWaitError as exc:
            self._set_busy(False)
            self._start_flood_wait("password", exc.seconds)
            return
        except Exception as exc:
            self._set_busy(False)
            self._show_step("password", error=f"Sign-in failed: {exc}")
            return
        self._set_busy(False)
        self._finish()

    def _finish(self) -> None:
        from .chat import ChatScreen

        self.app.switch_screen(ChatScreen())
