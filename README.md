# tgtui

Telegram in your terminal — keyboard only.

A sidebar with your conversations, a message pane, and a composer. Text-only
for now (media shows as `[media]`); images, video and voice are on the roadmap.

Built with [Textual](https://textual.textualize.io/) and
[Telethon](https://docs.telethon.dev/) (MTProto user client — it sees your own
chats, unlike a bot).

## Install

Requires Python 3.11+.

```bash
uv tool install git+https://github.com/Acid3croco/telegram-tui
# or from a local checkout:
uv tool install /path/to/telegram-tui
# or with pipx:
pipx install git+https://github.com/Acid3croco/telegram-tui
```

Then run:

```bash
tgtui
```

## First run

`tgtui` walks you through onboarding:

1. Create your **own** API credentials at <https://my.telegram.org> →
   "API development tools" (free, takes a minute).
2. Enter the `api_id` and `api_hash`.
3. Enter your phone number; Telegram sends a login code to your Telegram app
   (or SMS). Enter it, plus your 2FA password if you have one.

> **Warning — account safety.** Telegram is known to ban *fresh* accounts that
> log in through third-party clients, sometimes within minutes. Use an
> established account, and always your own api_id/api_hash. See Telethon's FAQ
> on bans for details.

## Keys

| Key | Where | Action |
| --- | --- | --- |
| `↑`/`↓` or `j`/`k` | chat list | move between chats |
| `Enter` | chat list | open the selected chat |
| `Enter` | composer | send the message |
| `Esc` | anywhere | back to the chat list |
| `←` | empty composer | back to the chat list |
| `→` | chat list | open the selected chat |
| `↑` | empty composer | pick a message to reply to |
| `↑`/`↓` | picking a message | walk the conversation |
| `→` | picking a message | reply to it — back to the composer, message outlined |
| `Esc` | picking a message | back to the composer, nothing armed |
| `Esc` | composer, reply armed | cancel the reply |
| `PgUp`/`PgDn` | in a chat | scroll messages (focus stays in the composer) |
| `Home`/`End` | empty composer | jump to the top (loads older) / bottom of the chat |
| `Ctrl+K` | anywhere | search palette: jump to any chat, contact or @username |
| `Tab` | anywhere | cycle focus |
| `r` | chat list focused | refresh chats + messages |
| `Ctrl+Q` | anywhere | quit |

Incoming messages appear live; unread counts and previews update in the
sidebar. Your outgoing messages show `✓` (sent) and `✓✓` (seen) — Telegram
exposes no separate "delivered" state. When the other side is typing,
recording or uploading, a hint appears above the composer and replaces the
chat's preview in the sidebar.

To answer a specific message, press `↑` on an empty composer, walk to it with
`↑`/`↓` and press `→`. The message stays outlined while you type, so you can
always see what your next `Enter` is answering.

## Security notes

- Config (`api_id`/`api_hash`) is stored in `~/.config/tgtui/config.json`
  (mode 0600).
- The login session is stored in `~/.local/share/tgtui/tgtui.session`
  (mode 0600). **This file grants full access to your Telegram account with
  no 2FA re-prompt** — never share it, copy it, or commit it. Deleting it
  logs this machine out.
- Messages are rendered as plain text — chat content can't inject terminal
  formatting.

## Troubleshooting

- Logs go to `~/.local/state/tgtui/tgtui.log`. Run `tgtui --debug` for full
  verbosity (including Telethon's protocol logging) and
  `tail -f ~/.local/state/tgtui/tgtui.log` in another terminal to watch live.
- Connecting and the authorization check time out after 40s/20s with a
  visible error instead of hanging — retry from the screen you're on.
- "tgtui is already running in another terminal": only one instance can use
  the session at a time.

## Development

```bash
uv sync
uv run tgtui
uv run pytest
```

## Roadmap

- Media: preview images (chafa), download files, play voice notes externally
- Message deletion events, reactions
- Lazy-loading of dialogs beyond the first 500
- Multiple accounts
