"""Application entry point."""

from __future__ import annotations

import argparse
import asyncio
import logging
from logging.handlers import RotatingFileHandler

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Static

from .paths import load_config, log_file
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
        # Textual installs asyncio's eager task factory (Python 3.12+) when
        # running on a real terminal driver. Under eager execution Telethon's
        # sender loops run inline at create_task — before the sender flags
        # itself connected — so they exit immediately and every RPC hangs
        # forever ("Connecting to Telegram…" never resolving). Reverting to
        # the standard (lazy) factory restores the ordering Telethon assumes;
        # eager tasks are only a Textual performance optimization.
        import asyncio

        asyncio.get_running_loop().set_task_factory(None)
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


def _setup_logging(debug: bool) -> None:
    """File logging only — the terminal belongs to the TUI."""
    handler = RotatingFileHandler(log_file(), maxBytes=1_000_000, backupCount=1)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
    )
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    logging.getLogger(__package__).info(
        "tgtui starting (debug=%s), log file: %s", debug, log_file()
    )


async def _amain() -> None:
    app = TgTuiApp()
    try:
        await app.run_async()
    finally:
        # Guaranteed teardown on every exit path (worker crash, SIGTERM, …),
        # not just the ctrl+q action.
        await app.service.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="tgtui", description="Telegram in your terminal, keyboard only."
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help=f"verbose logging (incl. Telethon protocol) to {log_file()}",
    )
    args = parser.parse_args()
    _setup_logging(debug=args.debug)
    asyncio.run(_amain())


if __name__ == "__main__":
    main()
