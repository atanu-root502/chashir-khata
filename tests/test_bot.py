"""Offline: one whole bot turn with Telegram, Geniffy, Gemini and Sarvam replaced by fakes."""
import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from geniffy import GeniffyError
from telegram.error import NetworkError, TimedOut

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


async def _two_retries_at_once(*_, **__):
    await asyncio.gather(advisor.on_wait.get()(), advisor.on_wait.get()())


@pytest.mark.parametrize("kind", ["text", "photo"])
def test_farmer_is_asked_to_wait_once_while_gemini_is_retried(world, monkeypatch, kind):
    press("consent:yes")
    if kind == "text":
        async def advise(*_):
            await _two_retries_at_once()
            return world.answer
        monkeypatch.setattr(bot.advisor, "advise", advise)
        m = send(message())
    else:
        monkeypatch.setattr(bot, "_photo", AsyncMock(return_value=b"jpeg"))
        monkeypatch.setattr(bot.photo, "look", _two_retries_at_once)  # returns None: Gemini never answered
        m = message()
        m.caption = None
        asyncio.run(bot.seen(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    assert [c.args[0] for c in m.reply_text.await_args_list].count("একটু অপেক্ষা করুন…") == 1
    m.reply_voice.assert_awaited_once()


def test_a_failed_wait_message_does_not_lose_the_answer():
    asyncio.run(bot._please_wait(SimpleNamespace(reply_text=AsyncMock(side_effect=TimedOut())))())


def incoming(kind, get_file):
    file = SimpleNamespace(duration=5, file_size=1000, get_file=get_file)
    m = message(text=None, voice=file if kind == "voice" else None)
    m.photo, m.document, m.caption = ((file,) if kind == "photo" else ()), None, None
    handler = bot.heard if kind == "voice" else bot.seen
    asyncio.run(handler(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m


@pytest.fixture
def understood(monkeypatch):
    monkeypatch.setattr(bot.speech, "transcribe", AsyncMock(return_value=WORDS))
    monkeypatch.setattr(bot.photo, "shrink", AsyncMock(return_value=b"jpeg"))
    monkeypatch.setattr(bot.photo, "look", AsyncMock(return_value=None))


@pytest.mark.parametrize("kind", ["voice", "photo"])
@pytest.mark.parametrize("stage", ["get_file", "download"])
def test_a_failed_download_is_retried_once(world, understood, kind, stage):
    press("consent:yes")
    good = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"data")))
    bad = SimpleNamespace(download_as_bytearray=AsyncMock(side_effect=NetworkError("lost")))
    get_file = AsyncMock(side_effect=[TimedOut() if stage == "get_file" else bad, good])
    m = incoming(kind, get_file)
    assert get_file.await_count == 2
    m.reply_voice.assert_awaited_once()


@pytest.mark.parametrize("kind", ["voice", "photo"])
def test_farmer_is_told_when_the_download_fails_twice(world, understood, kind):
    press("consent:yes")
    get_file = AsyncMock(side_effect=TimedOut())
    m = incoming(kind, get_file)
    assert get_file.await_count == 2
    m.reply_text.assert_awaited_once_with("নেটওয়ার্ক সমস্যা, আবার পাঠান")
    assert world.calls == []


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
