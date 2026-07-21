"""Application entry point."""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Static

from .paths import load_config
from .screens.chat import ChatScreen
from .screens.onboarding import OnboardingScreen
from .service import AlreadyRunningError, TelegramService


class TgTuiApp(App):
    TITLE = "tgtui"
    CSS_PATH = "tgtui.tcss"
    BINDINGS = [Binding("ctrl+q", "quit", "Quit", priority=True)]

    def __init__(self) -> None:
        super().__init__()
        self.service = TelegramService()

    def compose(self) -> ComposeResult:
        yield Static("Connecting to Telegram…", id="boot")

    def on_mount(self) -> None:
        self.run_worker(self._startup(), exclusive=True)

    async def _startup(self) -> None:
        config = load_config()
        if config is None:
            self.push_screen(OnboardingScreen())
            return
        try:
            await self.service.connect(config["api_id"], config["api_hash"])
            authorized = await self.service.is_authorized()
        except AlreadyRunningError:
            self.exit(
                return_code=1,
                message="tgtui is already running in another terminal.",
            )
            return
        except Exception as exc:
            self.push_screen(
                OnboardingScreen(start_at="api_id", error=f"Could not connect: {exc}")
            )
            return
        if authorized:
            self.push_screen(ChatScreen())
        else:
            self.push_screen(OnboardingScreen(start_at="phone"))

    async def action_quit(self) -> None:
        await self.service.disconnect()
        self.exit()


async def _amain() -> None:
    app = TgTuiApp()
    try:
        await app.run_async()
    finally:
        # Guaranteed teardown on every exit path (worker crash, SIGTERM, …),
        # not just the ctrl+q action.
        await app.service.disconnect()


def main() -> None:
    import asyncio

    asyncio.run(_amain())


if __name__ == "__main__":
    main()
