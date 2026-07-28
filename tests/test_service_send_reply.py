"""Telegram answers a send with a short update that carries no reply header."""

from __future__ import annotations

from types import SimpleNamespace

from tgtui.service import TelegramService


class _SentMessage(SimpleNamespace):
    """What Telethon hands back for a freshly sent reply: no reply header."""


def _message() -> _SentMessage:
    return _SentMessage(
        id=315241,
        chat_id=5007490180,
        message="et voici la reponse",
        date=None,
        out=True,
        media=None,
        edit_date=None,
        reply_to_msg_id=None,
        reply_to=None,
        sender=None,
        sender_id=1,
        chat=None,
    )


async def test_a_sent_reply_keeps_the_target_the_caller_asked_for():
    service = TelegramService()

    async def fake_send_message(chat_id, text, parse_mode=None, reply_to=None):
        return _message()

    service.client = SimpleNamespace(send_message=fake_send_message)
    item = await service.send(5007490180, "et voici la reponse", reply_to=315239)
    assert item.reply_to_id == 315239, "the quote would vanish until a reload"


async def test_a_plain_send_still_answers_nothing():
    service = TelegramService()

    async def fake_send_message(chat_id, text, parse_mode=None, reply_to=None):
        return _message()

    service.client = SimpleNamespace(send_message=fake_send_message)
    item = await service.send(5007490180, "coucou")
    assert item.reply_to_id is None
