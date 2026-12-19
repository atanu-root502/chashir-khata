"""Offline: one whole bot turn with Telegram, Geniffy, Gemini and Sarvam replaced by fakes."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from geniffy import GeniffyError

import advisor
import bot
import speech
import state

USER, DAY = 1, date(2026, 12, 1)
WORDS = "পাতায় দাগ"


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "PATH", tmp_path / "state.sqlite3")
    calls = []
    answer = advisor.Answer("ক্ষেত দেখুন।", "আবার দেখুন", DAY)
    monkeypatch.setattr(bot.memory, "recall", lambda u, cue: calls.append(("recall", u, cue)) or "notes")
    monkeypatch.setattr(bot.memory, "remember", lambda u, w, d: calls.append(("remember", u, w, d)))
    monkeypatch.setattr(bot.memory, "correct", lambda u, *a: calls.append(("correct", u, *a)) or True)
    monkeypatch.setattr(bot.memory, "forget", lambda u: calls.append(("forget", u)))
    monkeypatch.setattr(bot.advisor, "advise", AsyncMock(return_value=answer))
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(return_value=b"OggS"))
    state.set_today(USER, DAY)
    return SimpleNamespace(calls=calls, answer=answer)


def message(text=WORDS, voice=None):
    return SimpleNamespace(text=text, voice=voice, reply_text=AsyncMock(), reply_voice=AsyncMock(),
                           chat=SimpleNamespace(send_action=AsyncMock()))


def send(m):
    asyncio.run(bot.heard(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m


def press(data):
    query = SimpleNamespace(data=data, answer=AsyncMock(), edit_message_text=AsyncMock())
    asyncio.run(bot.pressed(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER)), None))
    return query


@pytest.fixture(autouse=True)
def fresh_locks():
    bot.turn.clear()  # each asyncio.run has its own event loop


def test_nothing_happens_without_consent(world):
    m = send(message())
    m.reply_text.assert_awaited_once_with(bot.ASK_CONSENT)
    press("consent:no")
    send(message())
    assert world.calls == []


def test_turn_recalls_then_speaks_then_saves_only_the_farmers_words(world):
    press("consent:yes")
    m = send(message())
    assert world.calls == [("recall", USER, WORDS), ("remember", USER, WORDS, DAY)]
    m.reply_voice.assert_awaited_once()
    m.reply_text.assert_awaited_once_with(world.answer.line(DAY))


def test_a_change_corrects_the_old_fact_and_saves_the_dated_words(world):
    press("consent:yes")
    world.answer.changed, world.answer.old_fact = "crop", "The user grows rice."
    send(message())
    assert world.calls[1:] == [("correct", USER, "The user grows rice.", WORDS, DAY), ("remember", USER, WORDS, DAY)]


def test_reply_falls_back_to_text_when_speech_is_down(world, monkeypatch):
    press("consent:yes")
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(side_effect=speech.SpeechError("HTTP 402")))
    m = send(message())
    m.reply_text.assert_awaited_once_with(world.answer.spoken(DAY))
    assert world.calls[-1][0] == "remember"


def test_long_voice_notes_are_refused_politely(world):
    press("consent:yes")
    m = send(message(text=None, voice=SimpleNamespace(duration=31)))
    m.reply_text.assert_awaited_once_with(bot.TOO_LONG)
    assert world.calls == []


def test_farmer_is_told_when_memory_is_down(world, monkeypatch):
    def down(*_):
        raise GeniffyError("down", request_id="req_1")
    press("consent:yes")
    monkeypatch.setattr(bot.memory, "recall", down)
    monkeypatch.setattr(bot.memory, "remember", down)
    m = send(message())
    assert bot.advisor.advise.await_args.args[3] is False  # the advisor knows it has no memory
    m.reply_text.assert_awaited_with(bot.NOT_SAVED)


def test_forget_needs_a_yes_and_withdraws_consent(world):
    press("consent:yes")
    press("forget:no")
    assert world.calls == [] and state.has_consent(USER)
    press("forget:yes")
    assert world.calls == [("forget", USER)] and not state.has_consent(USER)


def test_keys_never_reach_the_log(monkeypatch):
    import logging
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:secret")
    record = logging.LogRecord("x", logging.ERROR, "", 0, "GET /bot123:secret/getMe", None, None)
    assert "secret" not in bot.HideKeys().format(record)
