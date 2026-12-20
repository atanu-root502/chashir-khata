"""Offline: asking the farmer's name, using it, and changing it."""
import asyncio
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from geniffy import GeniffyError

import advisor
import bot
import memory
import state

USER, DAY = 9, date(2026, 12, 1)
FARM = "নদীর ধারের জমিতে ধানের পাতায় দাগ"


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Everything outside is fake. world.heard is what Gemini reads as the name."""
    monkeypatch.setattr(state, "PATH", tmp_path / "state.sqlite3")
    monkeypatch.setattr(bot, "RETRY_WAIT", 0)
    bot.turn.clear()
    w = SimpleNamespace(calls=[], heard=advisor.NameHeard("রহিমদা"), reads=0)

    async def read_name(_):
        w.reads += 1
        if isinstance(w.heard, Exception):
            raise w.heard
        return w.heard
    answer = advisor.Answer("ক্ষেত দেখুন।", "আবার দেখুন", DAY)
    monkeypatch.setattr(bot.advisor, "read_name", read_name)
    monkeypatch.setattr(bot.advisor, "advise", AsyncMock(return_value=answer))
    monkeypatch.setattr(bot.advisor, "in_bengali", AsyncMock(return_value="• ধান"))
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(return_value=b"OggS"))
    monkeypatch.setattr(bot.speech, "transcribe", AsyncMock(return_value="আমার নাম রহিমদা"))
    monkeypatch.setattr(bot.memory, "recall", lambda *_: "notes")
    monkeypatch.setattr(bot.memory, "context", lambda *_: "notes")
    monkeypatch.setattr(bot.memory, "remember", lambda u, words, d: w.calls.append(("remember", words, d)))
    monkeypatch.setattr(bot.memory, "correct_name", lambda u, *a: w.calls.append(("correct", *a)) or True)
    state.set_today(USER, DAY)
    return w


def agree(choice="yes"):
    query = SimpleNamespace(data=f"consent:{choice}", message=None, answer=AsyncMock(), edit_message_text=AsyncMock())
    asyncio.run(bot.pressed(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER)), None))
    return query.edit_message_text.await_args.args[0]


def send(text, handler=bot.heard, voice=None):
    m = SimpleNamespace(text=text, voice=voice, reply_text=AsyncMock(), reply_voice=AsyncMock(),
                        date=datetime.now(timezone.utc), chat=SimpleNamespace(send_action=AsyncMock()))
    asyncio.run(handler(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m.reply_text.await_args.args[0]


def spoken():
    return bot.speech.speak.await_args.args[0]


def test_the_question_asks_for_a_made_up_name():
    assert "আপনার নাম কী?" in bot.ASK_NAME and "মনগড়া" in bot.ASK_NAME


@pytest.mark.parametrize("by_voice", [False, True])
def test_the_name_is_saved_as_a_farmer_fact_and_greeted(world, by_voice):
    assert "আপনার নাম কী?" in agree()
    file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"ogg")))
    voice = SimpleNamespace(duration=2, get_file=AsyncMock(return_value=file)) if by_voice else None
    reply = send(None if by_voice else "রহিমদা", voice=voice)
    assert reply == spoken() == bot.NAME_HEARD.format("রহিমদা")
    assert world.calls == [("remember", "আমার নাম রহিমদা।", DAY)] and state.profile(USER)["name"] == "রহিমদা"
    bot.advisor.advise.assert_not_awaited()


def test_a_known_name_is_used_and_never_asked_again(world):
    agree()
    send("রহিমদা")
    assert send(FARM).startswith("রহিমদা, ") and spoken().startswith("রহিমদা, ")
    assert world.reads == 1  # an ordinary message costs no extra request
    assert send("/memory", bot.show_memory).startswith("📒 রহিমদা, ")
    assert send("/start", bot.start).startswith("নমস্কার রহিমদা!")
    assert agree() == bot.NAME_HEARD.format("রহিমদা")
    assert "নাম: রহিমদা" in send("/profile", bot.show_profile)


def test_a_farmer_who_talks_about_the_farm_instead_is_answered_and_not_asked_again(world):
    agree()
    world.heard = advisor.NameHeard("", more=True)
    assert send(FARM) and world.calls == [("remember", FARM, DAY)]
    send(FARM)
    assert world.reads == 1 and not spoken().startswith("রহিমদা")


def test_a_name_with_a_farm_question_gets_both(world):
    agree()
    world.heard = advisor.NameHeard("রহিমদা", more=True)
    words = f"আমি রহিমদা, {FARM}"
    assert send(words).startswith("রহিমদা, ")
    assert world.calls == [("remember", "আমার নাম রহিমদা।", DAY), ("remember", words, DAY)]


def test_a_changed_name_corrects_geniffy_and_the_profile(world):
    agree()
    send("রহিমদা")
    world.calls.clear()
    world.heard = advisor.NameHeard("করিমদা")
    assert send("আমার নাম আসলে করিমদা") == bot.NAME_CHANGED.format("করিমদা")
    assert world.calls == [("correct", "রহিমদা", "করিমদা", DAY), ("remember", "আমার নাম করিমদা।", DAY)]
    assert state.profile(USER)["name"] == "করিমদা"


def test_the_profile_waits_for_geniffy(world, monkeypatch):
    def down(*_):
        raise GeniffyError("down", request_id="req_1")
    agree()
    monkeypatch.setattr(bot.memory, "remember", down)
    assert send("রহিমদা") == bot.NOT_SAVED and state.profile(USER)["name"] is None  # so the next try works


def test_no_answer_from_gemini_keeps_waiting_for_the_name(world):
    agree()
    world.heard = advisor.GeminiOffline("ConnectError")
    assert send("রহিমদা") == bot.NETWORK_PROBLEM and state.profile(USER)["name"] is None
    world.heard = None
    send("রহিমদা")
    assert state.profile(USER)["name"] is None


def test_no_name_is_read_without_consent(world):
    agree("no")
    assert send("আমার নাম রহিমদা") == bot.ASK_CONSENT and world.reads == 0 and world.calls == []


@pytest.mark.parametrize("raw", [
    {"name": "করিম"}, {"name": "রহিম ৫"}, {"name": "প্রপিকোনাজল"}, {"name": "রহিম <b>"}, {"name": "ক" * 21}])
def test_only_a_real_name_the_farmer_said_is_accepted(raw):
    with pytest.raises(advisor.BadAnswer):
        advisor._name(raw, f"আমার নাম রহিম ৫ রহিম <b> প্রপিকোনাজল {'ক' * 21}")


def test_names_are_read_exactly_as_said():
    assert advisor._name({"name": "রহিম শেখ", "more": False}, "আমার নাম রহিম শেখ।") == advisor.NameHeard("রহিম শেখ")


def test_the_old_name_is_found_by_the_farmers_own_words(monkeypatch):
    quotes = {1: "[2026-12-01] আমার নাম রহিমদা।", 2: "আমার ছেলের নাম সুমন।", 3: None}
    corrected = []
    memories = SimpleNamespace(correct=lambda i, text: corrected.append((i, text)),
                               get=lambda i: SimpleNamespace(memory=SimpleNamespace(quote=quotes[i])))
    space = SimpleNamespace(memories=memories, search=lambda *_, **__: [SimpleNamespace(id=i) for i in quotes])
    monkeypatch.setattr(memory, "space_for", lambda _: space)
    assert memory.correct_name(USER, "রহিমদা", "করিমদা", DAY)
    assert corrected == [(1, "[2026-12-01] আমার নাম করিমদা।")]
    assert not memory.correct_name(USER, "মিনাদি", "করিমদা", DAY)
