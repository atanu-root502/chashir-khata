"""Offline: one whole bot turn with Telegram, Geniffy, Gemini and Sarvam replaced by fakes."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from geniffy import GeniffyError
from telegram.constants import ChatAction
from telegram.error import BadRequest, NetworkError, TimedOut
from telegram.ext import CommandHandler

from src.app import bot
from src.server import advisor, speech, state

USER, DAY = 1, date(2026, 12, 1)
WORDS = "পাতায় দাগ"
WAIT, NETWORK, SORRY = "একটু অপেক্ষা করুন…", "নেটওয়ার্ক সমস্যা, একটু পরে আবার পাঠান", "দেরির জন্য দুঃখিত"


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "PATH", tmp_path / "state.sqlite3")
    calls = []
    answer = advisor.Answer("ক্ষেত দেখুন।", "আবার দেখুন", DAY)
    monkeypatch.setattr(bot.memory, "recall", lambda u, cue: calls.append(("recall", u, cue)) or "notes")
    monkeypatch.setattr(bot.memory, "said_about", lambda *_: [])
    monkeypatch.setattr(bot.memory, "remember", lambda u, w, d: calls.append(("remember", u, w, d)))
    monkeypatch.setattr(bot.memory, "correct", lambda u, *a: calls.append(("correct", u, *a)) or True)
    monkeypatch.setattr(bot.memory, "forget", lambda u: calls.append(("forget", u)))
    monkeypatch.setattr(bot.advisor, "advise", AsyncMock(return_value=answer))
    monkeypatch.setattr(bot.advisor, "read_name", AsyncMock(return_value=advisor.NameHeard("", more=True)))
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(return_value=b"OggS"))
    state.set_today(USER, DAY)
    return SimpleNamespace(calls=calls, answer=answer)


def message(text=WORDS, voice=None, minutes_old=0):
    return SimpleNamespace(text=text, voice=voice, reply_text=AsyncMock(), reply_voice=AsyncMock(),
                           date=datetime.now(timezone.utc) - timedelta(minutes=minutes_old), chat=SimpleNamespace(send_action=AsyncMock()))


def send(m):
    asyncio.run(bot.heard(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m


def texts(m):
    return [c.args[0] for c in m.reply_text.await_args_list]


def tap(m, user=USER):
    """Tap the button under the last reply. Returns what is then said aloud, or "" when no new audio was made."""
    [[button]] = m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
    assert button.text == bot.LISTEN
    before = bot.speech.speak.await_count
    tap.message = message(minutes_old=60)
    query = SimpleNamespace(data=button.callback_data, message=tap.message, answer=AsyncMock())
    asyncio.run(bot.tell_more(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=user)), None))
    query.answer.assert_awaited_once()
    return bot.speech.speak.await_args.args[0] if bot.speech.speak.await_count > before else ""


def press(data, **errors):
    query = SimpleNamespace(data=data, message=message(minutes_old=60), **{
        name: AsyncMock(side_effect=errors.get(name)) for name in ("answer", "edit_message_text")})
    asyncio.run(bot.pressed(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER)), None))
    return query


@pytest.fixture(autouse=True)
def fresh_locks(monkeypatch):
    bot.turn.clear()  # each asyncio.run has its own event loop
    bot.to_confirm.clear()
    bot.to_size.clear()
    bot.kept.clear()
    monkeypatch.setattr(bot, "RETRY_WAIT", 0)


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
    assert texts(m) == [world.answer.line(DAY)] and tap(m).startswith(world.answer.advice)


def test_a_change_corrects_the_old_fact_and_saves_the_dated_words(world):
    press("consent:yes")
    world.answer.changed, world.answer.old_fact = "crop", "The user grows rice."
    send(message())
    assert world.calls[1:] == [("correct", USER, "The user grows rice.", WORDS, DAY), ("remember", USER, WORDS, DAY)]


def test_reply_falls_back_to_text_when_speech_is_down(world, monkeypatch):
    press("consent:yes")
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(side_effect=speech.SpeechError("HTTP 402")))
    m = send(message())
    m.reply_text.assert_awaited_once_with(world.answer.text(DAY))
    assert world.calls[-1][0] == "remember"


async def _two_retries_at_once(*_, **__):
    await asyncio.gather(advisor.on_wait.get()(), advisor.on_wait.get()())


@pytest.mark.parametrize("kind", ["text", "photo"])
def test_farmer_is_asked_to_wait_once_while_gemini_is_retried(world, monkeypatch, kind):
    press("consent:yes")
    if kind == "text":
        async def advise(*_, **__):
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
    assert texts(m).count(WAIT) == 1
    m.reply_voice.assert_awaited_once()


def test_a_failed_wait_message_does_not_lose_the_answer():
    asyncio.run(bot.Exchange(SimpleNamespace(reply_text=AsyncMock(side_effect=TimedOut()))).please_wait())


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
    assert get_file.await_count == 2 and texts(m).count(WAIT) == 1
    m.reply_voice.assert_awaited_once()


@pytest.mark.parametrize("kind", ["voice", "photo"])
def test_farmer_is_told_when_the_download_fails_twice(world, understood, kind):
    press("consent:yes")
    get_file = AsyncMock(side_effect=TimedOut())
    m = incoming(kind, get_file)
    assert get_file.await_count == 2
    assert texts(m) == [WAIT, NETWORK] and world.calls == []


def voice_note():
    file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"ogg")))
    return incoming("voice", AsyncMock(return_value=file))


def test_sarvam_listening_is_retried_once_then_the_farmer_is_told(world, understood, monkeypatch):
    press("consent:yes")
    offline = speech.SpeechOffline("ConnectTimeout")
    monkeypatch.setattr(bot.speech, "transcribe", AsyncMock(side_effect=[offline, WORDS]))
    m = voice_note()
    assert texts(m) == [WAIT, world.answer.line(DAY)] and m.reply_voice.await_count == 1
    world.calls.clear()
    monkeypatch.setattr(bot.speech, "transcribe", AsyncMock(side_effect=offline))
    assert texts(voice_note()) == [WAIT, NETWORK]
    assert bot.speech.transcribe.await_count == 2 and world.calls == []


def test_sarvam_speaking_is_retried_once_then_the_answer_comes_as_text(world, monkeypatch):
    press("consent:yes")
    offline = speech.SpeechOffline("ReadTimeout")
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(side_effect=[offline, b"OggS"]))
    m = send(message())
    assert texts(m) == [WAIT, world.answer.line(DAY)] and m.reply_voice.await_count == 1
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(side_effect=offline))
    assert texts(send(message())) == [WAIT, world.answer.text(DAY)]
    assert bot.speech.speak.await_count == 2


def test_sending_the_voice_note_is_retried_once_then_the_answer_comes_as_text(world):
    press("consent:yes")
    m = message()
    m.reply_voice.side_effect = [TimedOut(), None]
    assert texts(send(m)) == [WAIT, world.answer.line(DAY)]
    m = message()
    m.reply_voice.side_effect = NetworkError("lost")
    assert texts(send(m)) == [WAIT, world.answer.text(DAY)] and m.reply_voice.await_count == 2


def test_network_message_when_the_answer_cannot_be_sent_in_any_form(world):
    press("consent:yes")
    m = message()
    m.reply_voice.side_effect = TimedOut()

    async def only_short_messages(text, **_):
        if text not in (WAIT, NETWORK):
            raise TimedOut()
    m.reply_text.side_effect = only_short_messages
    assert texts(send(m))[-1] == NETWORK
    assert world.calls[-1] == ("remember", USER, WORDS, DAY)


def test_network_message_when_only_the_voice_note_arrives_because_the_text_has_the_dose(world):
    press("consent:yes")
    m = message()
    m.reply_text.side_effect = [TimedOut(), None, TimedOut(), None]  # text, wait, text again, network message
    assert texts(send(m))[-1] == NETWORK and m.reply_voice.await_count == 1


def test_a_dead_network_never_crashes_the_turn_or_loses_the_words(world):
    press("consent:yes")
    m = message()
    m.reply_voice.side_effect = m.reply_text.side_effect = m.chat.send_action.side_effect = TimedOut()
    send(m)
    assert texts(m).count(WAIT) == 1 and world.calls[-1] == ("remember", USER, WORDS, DAY)


@pytest.mark.parametrize("kind", ["text", "photo"])
def test_farmer_is_told_when_gemini_cannot_be_reached_and_the_words_are_kept(world, understood, monkeypatch, kind):
    press("consent:yes")
    offline = AsyncMock(side_effect=advisor.GeminiOffline("ConnectError"))
    monkeypatch.setattr(bot.advisor, "advise", offline)
    monkeypatch.setattr(bot.photo, "look", offline)
    if kind == "text":  # every model failed, the fallback too: the safe Bengali reply, which ends with a dated step
        bot.to_confirm[USER] = "blast"
        m = send(message())
        assert bot.to_confirm == {USER: "blast"}  # so a resent "yes" still means the same photo
        assert texts(m) == [advisor.fallback(DAY).line(DAY)] and world.calls[-1][0] == "remember"
        assert "নিশ্চিত না হয়ে" in bot.speech.speak.await_args.args[0]
        return
    m = incoming("photo", AsyncMock())  # vision failed: describe the leaf or try again
    assert texts(m) == [bot.photo.cannot_look(DAY).line(DAY)] and world.calls[-1][0] == "remember"


@pytest.mark.parametrize("slow, waits", [(0.01, 1), (60, 0)])
def test_slow_steps_bring_one_wait_message_and_are_not_cut_off(world, monkeypatch, slow, waits):
    press("consent:yes")
    monkeypatch.setattr(bot, "SLOW", slow)

    async def speak(_):
        await asyncio.sleep(0.05)
        return b"OggS"

    async def advise(*_, **__):
        await asyncio.sleep(0.05)
        return world.answer
    monkeypatch.setattr(bot.speech, "speak", speak)
    monkeypatch.setattr(bot.advisor, "advise", advise)
    m = send(message())
    assert texts(m) == [WAIT] * waits + [world.answer.line(DAY)]
    m.reply_voice.assert_awaited_once()


def test_recording_status_repeats_until_the_answer_and_stops_before_saving(world, monkeypatch):
    press("consent:yes")
    monkeypatch.setattr(bot, "ACTION_EVERY", 0.01)
    m, seen = message(), []

    async def advise(*_, **__):
        await asyncio.sleep(0.1)
        return world.answer

    async def save(*_):
        seen.append(m.chat.send_action.await_count)
        await asyncio.sleep(0.05)
        seen.append(m.chat.send_action.await_count)
    monkeypatch.setattr(bot.advisor, "advise", advise)
    monkeypatch.setattr(bot, "_save", save)
    send(m)
    assert seen[0] == seen[1] >= 3
    assert {c.args[0] for c in m.chat.send_action.await_args_list} == {ChatAction.RECORD_VOICE}


def test_old_messages_get_an_apology_in_voice_and_text(world):
    press("consent:yes")
    m = send(message(minutes_old=3))
    assert bot.speech.speak.await_args.args[0].startswith(SORRY) and texts(m)[0].startswith(SORRY)
    m = send(message(minutes_old=1))
    assert SORRY not in bot.speech.speak.await_args.args[0] + texts(m)[0]


def test_old_commands_and_old_error_replies_get_an_apology(world, understood):
    m = message(minutes_old=10)
    asyncio.run(bot.start(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    assert texts(m) == [f"{SORRY}। {bot.WELCOME}"] and m.reply_text.await_args.kwargs["reply_markup"]
    assert texts(send(message(minutes_old=10))) == [f"{SORRY}। {bot.ASK_CONSENT}"]


def test_a_button_press_survives_network_trouble(world):
    query = press("consent:yes", answer=BadRequest("Query is too old"), edit_message_text=[TimedOut(), None])
    assert state.has_consent(USER) and texts(query.message) == [WAIT]
    query = press("consent:yes", edit_message_text=[TimedOut(), BadRequest("Message is not modified")])
    assert texts(query.message) == [WAIT]  # the first try did arrive
    query = press("forget:yes", edit_message_text=TimedOut())
    assert texts(query.message) == [WAIT, NETWORK] and not state.has_consent(USER)


@pytest.fixture
def app(monkeypatch):
    """The real application that main() builds, without starting it."""
    built = []
    for key in bot.KEYS:
        monkeypatch.setenv(key, "1:x")
    monkeypatch.setattr(bot, "load_dotenv", lambda: None)
    monkeypatch.setattr(bot.logging, "basicConfig", lambda **_: None)
    monkeypatch.setattr(bot.Application, "run_polling", lambda app, **_: built.append(app))
    bot.main()
    return built[0]


def test_the_command_menu_matches_the_handlers(app):
    fake = SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()), bot_data={})

    async def started():
        await app.post_init(fake)
        assert not fake.bot_data["tick"].done()  # follow-ups and the forecast are looked at while the bot runs
        await app.post_shutdown(fake)
        await asyncio.sleep(0)
        assert fake.bot_data["tick"].cancelled()
    asyncio.run(started())  # what Telegram is sent on startup
    assert fake.bot.set_my_commands.await_args.args[0] == [
        ("start", "শুরু করুন ও অনুমতি দিন"), ("memory", "খাতায় কী মনে রেখেছি"), ("profile", "আপনার প্রোফাইল দেখুন"),
        ("mandi", "বাজারদর (নমুনা দাম)"), ("weather", "আবহাওয়া ও স্প্রে করার দিন"), ("join", "গ্রামের সঙ্গে যুক্ত হোন"),
        ("lite", "শুধু লেখা, ভয়েস ছাড়া (কম নেট)"), ("forget", "সব তথ্য মুছে ফেলুন"), ("date", "ডেমো তারিখ বদলান"),
        ("village", "কৃষিকর্মীদের জন্য: গ্রামের খবর"), ("alert", "কৃষিকর্মীদের জন্য: সতর্কবার্তা পাঠান")]
    handled = [c for h in app.handlers[0] if isinstance(h, CommandHandler) for c in h.commands]
    assert handled == ["start", "memory", "profile", "mandi", "weather", "join", "lite", "forget", "date", "village", "alert"]


def test_the_bot_still_starts_when_the_menu_cannot_be_set(app):
    asyncio.run(app.post_init(SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock(side_effect=TimedOut())), bot_data={})))


def test_telegram_gets_generous_timeouts(app):
    for request in app.bot._request:  # one for get_updates, one for everything else
        limit = request._client.timeout
        assert (limit.connect, limit.read, limit.write, limit.pool) == (20, 30, 30, 10)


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


@pytest.mark.parametrize("arg, kept", [("2026-09-10", "2026-09-10"), ("2999-01-01", None), ("off", None), ("10-09-2026", None)])
def test_the_demo_clock_only_goes_back(arg, kept):
    m = message()
    asyncio.run(bot.set_date(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), SimpleNamespace(args=[arg])))
    assert (state.profile(USER) or {}).get("demo_date") == kept
    if arg == "2999-01-01":
        assert m.reply_text.await_args.args[0] == bot.DATE_PAST


def test_no_key_reaches_the_log(monkeypatch):
    import logging
    monkeypatch.setenv("LLM_FALLBACK_API_KEY", "sk-secret-123")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    line = bot.HideKeys("%(message)s").format(logging.LogRecord("x", 20, "", 0, "url /bot123:abc key sk-secret-123", (), None))
    assert "abc" not in line and "sk-secret" not in line
