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
| `↑` | empty composer | pick a message to reply to or edit (starts on screen) |
| `↑`/`↓` | picking a message | walk the conversation, quotes included |
| `→` | picking a message | reply to it — back to the composer, message marked |
| `←` | picking your own message | edit it — composer pre-filled, message marked |
| `Enter` | picking a quote | jump to the message it quotes |
| `Esc` | picking a message | back to the composer, nothing armed |
| `Esc` | composer, reply armed | cancel the reply |
| `Enter` | composer, edit armed | save the edit |
| `Esc` | composer, edit armed | cancel the edit and clear the composer |
| `PgUp`/`PgDn` | in a chat | scroll messages (at an edge, load older/newer) |
| `PgUp`/`PgDn` | picking a message | move the cursor a page (at an end, load older/newer) |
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
`↑`/`↓` and press `→`. `↑` starts on the last message you can actually see, so
paging into the past first and then pressing `↑` picks up where you are looking
rather than snapping back to the present; `PgUp`/`PgDn` then move the cursor by
a page at a time, keeping it on screen. The message stays marked while you type, so you can
always see what your next `Enter` is answering.

`←` on one of *your* messages edits it instead: the composer opens pre-filled
with the current text, cursor at the end, and the message is marked in another
colour until `Enter` saves the new version. Telegram only allows this on your
own messages, and for most chats only within 48 hours.

## Quoted replies

A message that answers another shows the original directly above itself — the
author and a couple of lines of the text, dimmed and in italics, with no gap
between the two so they read as one block. If the original can't be reached,
the quote says so rather than disappearing.

The quote is a stop of its own when you walk the conversation with `↑`/`↓`,
and `Enter` there jumps to the message being quoted: it lands in the middle of
the pane, with context above and below, and glows for a second so you can see
where you arrived. `→` and `←` on a quote act on the reply carrying it, just
as they do on the reply's own line.

If the original is further back than what's loaded, tgtui fetches a window of
history around it. That leaves you in the middle of the conversation, so
scrolling down loads newer messages just as scrolling up loads older ones —
one page per scroll, in both directions, until you're back at the present.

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
