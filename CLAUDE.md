# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync                                  # install deps (Python 3.13 pinned in .python-version)
uv run pytest -q                         # run all tests
uv run pytest tests/test_app.py::test_ctrl_k_search_jumps_to_chat  # single test
uv run ruff check src tests              # lint (CI-enforced)
uv run ruff format src tests             # format (CI checks --check)
uv run tgtui --debug                     # run the app; logs to ~/.local/state/tgtui/tgtui.log
uv tool install --force --reinstall --python 3.13 .   # install/update the real `tgtui` command
```

Releases: push a `v*` tag → `.github/workflows/release.yml` builds the sdist + wheel and attaches them to a GitHub Release (no PyPI). Install from a tag with `uv tool install git+https://github.com/Acid3croco/telegram-tui@vX.Y.Z`.

**Version bumps live in TWO places** — `pyproject.toml` and `src/tgtui/__init__.py` (`__version__` is sent to Telegram as `app_version`). Always bump before reinstalling: **uv caches built wheels by version**, so `uv tool install --force` without a bump silently ships the previous build (this caused a real production bug — see git log for `0.2.0`).

## Architecture

Three layers, one asyncio loop:

- **`service.py` (TelegramService)** — owns the Telethon client. The ONLY file that touches Telethon objects. Translates everything into the plain dataclasses in `models.py` (`ChatItem`, `MessageItem`) and exposes callbacks (`on_message`, `on_edit`, `on_read`, `on_typing`) that the UI assigns.
- **`screens/`** — Textual UI. `onboarding.py` is a step state machine (Telegram auth errors are transitions, never crashes). `chat.py` is the main screen and holds the client-side cache: dialog list, unread counts, message widgets, read-mark boundary, typing timers, the message-selection cursor and the armed reply/edit target. Telethon keeps no chat database, so this cache IS the client. `search.py` is the Ctrl+K palette (tdesktop-style word-prefix matching, accent-folded).
- **`app.py`** — entrypoint, wiring, logging, guaranteed `service.disconnect()` in a `finally`.

Event flow: Telethon handler (in service) → plain-model callback → `screen.post_message(...)` → `on_chat_screen_*` handler. Handlers on the Telethon side must stay tiny and cache-only.

## Invariants (each one fixed a real bug — don't regress them)

- **`TgTuiApp.on_mount` resets the loop's task factory to `None`.** Textual installs asyncio's eager task factory on real terminals; under it, Telethon's sender loops die at `create_task` and every RPC hangs forever. Headless `run_test()` does NOT reproduce this — only a real TTY does (test manually via tmux).
- **No network in the update/event path.** `_to_item(..., allow_fetch=False)` (the default) resolves names from `_sender_names`/`_chat_names` caches only. Per-event `get_entity` calls are a flood-ban trigger. `allow_fetch=True` is only for batch contexts (history, send result). The same rule governs quotes: `message.get_reply_message()` is an RPC and is never called at all — `_reply_preview` takes what the reply header already carries (`quote_text`), and the screen resolves the rest from `_msg_items` or, in a batch only, from one grouped `fetch_messages`. Telethon has no message database of its own, so there is no third cache to fall back on.
- **A page of quotes costs at most one extra RPC.** `_resolve_quotes` looks in the messages already on screen, then in the rest of the same page, and sends whatever is left as a single `get_messages(chat, ids=[...])` — the `ids` list is batched server-side. One lookup per reply would be a flood-wait on any busy chat. Unresolved quotes render "message unavailable"; that placeholder IS the error report, which is why the lookup's `except` is silent.
- **History pages are one per explicit scroll gesture, never a prefetch loop.** `MessagePane` announces its top and bottom edges; each announcement fetches at most one page, guarded by `_backfilling`/`_loading_newer` in flight and by `_history_exhausted`/`_at_live_edge` once an end is reached. `_at_live_edge` in particular exists because `_load_history` ends on a `scroll_end`, which announces the bottom on every single chat open — without it, opening any chat would spend a request asking for messages newer than the newest.
- **All Telegram-controlled or exception-derived text renders as plain `rich.text.Text`** (or `markup=False` for `notify()`). Textual parses `[...]` as markup; a message or error containing `[/x]` crashes the app otherwise.
- **Telethon RPCs that gate the UI get `asyncio.wait_for` timeouts** (`CONNECT_TIMEOUT`/`RPC_TIMEOUT`) — Telethon has none of its own and a wedged request means an unexplained frozen UI.
- **The session file is a credential** (full account access, no 2FA re-prompt): XDG data dir, 0600, flock single-instance guard in `_acquire_lock`. Config is saved only after Telegram validates credentials (at send_code), never at connect (connect succeeds with garbage creds).
- **Sidebar selection resolves by `ChatRow.chat_id`, never by list index** — index↔`self.chats` coupling desyncs under concurrent updates.
- **Escape is layered and the innermost layer wins**: in the composer it cancels an armed reply or edit (and only while one is armed — `Composer.armed`), in message-selection mode it drops back to the composer, otherwise the screen binding goes to the chat list. This rests on Textual's dispatch order — a widget's `_on_key` runs before that widget's own BINDINGS, and widget BINDINGS beat Screen BINDINGS (which is also why the screen's `ctrl+k` needs `priority=True`). Change the layering and you silently break one of the three.
- **The message-selection cursor, the reply target and the edit target are cleared on every chat switch** (`_load_history`) — all three are message ids scoped to the open chat, and a stale one would answer or rewrite in the wrong conversation.
- **The selection cursor walks ROWS, not message ids.** A reply contributes two stops — the quote it carries and the reply itself — and only `_selected_row` tells them apart. `_selected_id` is derived from it, so everything but Enter goes on being written in terms of messages: a quote row replies to and edits the message carrying it. The selection tint therefore lives on the row (`.msg.selected > .msg-header`, `.msg-quote.selected`) and never on the whole block, which would light both stops at once.
- **A jump replaces the message pane rather than splicing into it.** The window around a distant message need not touch what is on screen, and joining the two would draw a conversation with a silent hole in it. `_jump_to` therefore rebuilds, clears `_at_live_edge` and `_history_exhausted`, and re-applies the reply/edit marks (`_restore_marks`) — the armed target is still live, only its widget is gone. While `_at_live_edge` is false a live incoming message is NOT appended either: it belongs at the end of the conversation, not glued to a page from the past, so it only raises the pill.
- **A reply and an edit are never armed at once**: arming either clears the other, and `_sync_armed` recomputes the composer's Escape shadow from both instead of toggling it, so the order the two are armed and cleared in can't leave the flag lying.
- **Message marks live in the reserved `border-left: blank` gutter** (`.msg`), never in anything with a height of its own — a full border grows the message and shoves the whole conversation down. Reply and edit differ by colour there, not by shape.
- **The selection cursor is never off screen.** With a cursor, PgUp/PgDn move the CURSOR by a page of rows and let `_select_row` scroll after it — paging the pane alone stranded the cursor, and the next Up or Down teleported the view back to it. Without a cursor, Up from the composer starts on the last row the reader can SEE (`_entry_row`), not the newest message. Both halves ask `_visible_rows`, which compares each row widget's `region` against the pane's `scrollable_content_region` — SCREEN coordinates, because a quote's `virtual_region` is measured against the block carrying it, not the pane. The walls stay where they were: PgUp on the oldest row and PgDn on the newest still announce `NearTop`/`AtBottom`, which is the only thing that loads history now that paging no longer scrolls to an edge. `MessagePane` has to bind pageup/pagedown itself — a focused `ScrollableContainer` binds them to its own scroll, and a widget binding beats the screen's.
- **Live messages arriving during a history fetch are buffered** (`_live_buffer`) and flushed after the batch, else they render above older history.

## Testing

`tests/test_app.py` runs everything offline: onboarding via the real `TgTuiApp` with isolated XDG dirs (autouse fixture), chat behavior via a `Host` app + `FakeService` stub. Extend `FakeService` when adding service methods — `ChatScreen` calls them unconditionally. Keyboard flows are tested with `pilot.press(...)`; anything involving the real terminal driver (eager tasks, rendering) needs a manual tmux run, not `run_test()`.

Two traps that cost real time:

- **`Host` must load the app's stylesheet** (`CSS_PATH`). Without it a `MessageBlock` is a bare `Vertical`, which defaults to `height: 1fr` — it is `.msg` that makes it `auto` — so every message collapses to nothing and no test can say anything about scroll positions.
- **`pilot.press` and `pilot.pause` wait for every pending message**, animation refreshes included, so they always outlast a one-second fade. Assert a running animation by calling the action directly and checking before yielding to the loop; use `pilot.press` to assert the state it leaves behind.
