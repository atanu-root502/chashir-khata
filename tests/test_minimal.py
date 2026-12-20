"""Offline: minimal reading. A short voice note, one line to read, and the rest behind a button. Nothing safe gets lost."""
import asyncio
import re
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import BadRequest, TimedOut

import advisor
import bot
import guardrails
import mandi
import photo
import speech
import state
import storm
import village
from test_bot import DAY, NETWORK, USER, WAIT, fresh_locks, message, send, tap, texts, world  # noqa: F401

T = advisor.TREATMENTS
PLOTS = [{"bigha": 2}, {"bigha": 12.5, "katha": 15}, {"acre": 1.25}, {}]


def spray(key="blast", plot=None, **extra):
    return advisor.Answer("আজই ব্যবস্থা নিন।", "নদীর ধারের জমিতে স্প্রে করুন", DAY, T[key], plot={"bigha": 2} if plot is None else plot, **extra)


@pytest.fixture
def farmer(world):  # noqa: F811
    state.set_consent(USER, True)
    state.set_name(USER, "সুশীল বিশ্বাস")
    bot.advisor.advise.return_value = spray()
    return world


def spoken():
    return bot.speech.speak.await_args.args[0]


# ---- What is sent ----

def test_a_spray_is_one_voice_note_a_card_and_one_line(farmer):
    m = send(message())
    assert spoken() == f"সুশীল বিশ্বাস, ঝলসা রোগ মনে হচ্ছে, আজ, ১ ডিসেম্বর স্প্রে করুন। {advisor.GLOVES} {guardrails.DETAILS}"
    assert texts(m) == ["🏪 দোকানে দেখান: Tebuconazole 50% + Trifloxystrobin 25% WG — ৫২ গ্রাম",
                        "👉 নদীর ধারের জমিতে স্প্রে করুন — আজ, ১ ডিসেম্বর"]
    assert bot.speech.speak.await_count == 1  # the second voice note is not made yet
    assert "reply_markup" not in m.reply_text.await_args_list[0].kwargs


def test_the_button_says_product_dose_waiting_days_and_safety(farmer):
    said = tap(send(message()))
    for part in (T["blast"]["product_bn"], "আপনার ২ বিঘা জমিতে প্রায় ১৩০ লিটার জলে ৫২ গ্রাম", "১০ দিনের আগে আবার নয়",
                 "কাটার আগের ২১ দিনে নয়", "দস্তানা-মুখোশ পরুন, বৃষ্টির আগে বা জোর হাওয়ায় স্প্রে করবেন না"):
        assert part in said
    tap.message.reply_voice.assert_awaited_once_with(b"OggS")
    tap.message.reply_text.assert_not_awaited()


@pytest.mark.parametrize("from_photo", [False, True])
@pytest.mark.parametrize("plot", PLOTS)
@pytest.mark.parametrize("key", T)
def test_the_second_voice_note_never_drops_the_dose_or_the_safety(key, plot, from_photo):
    t, answer = T[key], spray(key, plot, from_photo=from_photo)
    said = answer.details(DAY)
    water, product = advisor.amounts(t, plot or {"acre": 1})
    assert len(said) <= 350 and guardrails.voice(said, limit=350) == said
    for part in (t["product_bn"], f"{advisor.bengali_number(water)} লিটার জলে {advisor.bengali_number(product)} {t['per_acre']['unit_bn']}",
                 f"কাটার আগের {advisor.bengali_number(t['pre_harvest_days'])} দিনে নয়", "দস্তানা-মুখোশ পরুন", "বৃষ্টির আগে", "হাওয়ায়",
                 f"{advisor.bengali_number(t['interval_days'])} দিনের আগে আবার নয়" if t["interval_days"] else "আগে কৃষি দপ্তরে জিজ্ঞেস করুন"):
        assert part in said
    assert ("পুকুরে" in said) == ("পুকুরে" in t["safety_bn"])
    assert ("মিললে স্প্রে নয়" in said) == from_photo and (plot or "এক একরে" in said)
    card = answer.card(DAY)
    assert card == f"🏪 দোকানে দেখান: {t['product']} — {'' if plot else 'প্রতি একরে '}{advisor.bengali_number(product)} {t['per_acre']['unit_bn']}"
    assert guardrails.outgoing(card, label=t["product"]) == card


def test_the_label_does_not_open_a_way_for_english_or_banned_names():
    assert guardrails.outgoing("🏪 দোকানে দেখান: Buy This Other Product Now", label=T["blast"]["product"]) == guardrails.CANNOT_SAY
    assert guardrails.outgoing("দোকানে দেখান: এন্ডোসালফান", label="এন্ডোসালফান") == guardrails.CANNOT_SAY


def test_without_a_spray_there_is_no_card(farmer):
    bot.advisor.advise.return_value = advisor.Answer("দাগ কমছে।", "ক্ষেত আবার\nদেখুন।", DAY + timedelta(days=3), speak="দাগ কমছে।")
    m = send(message())
    assert texts(m) == ["👉 ক্ষেত আবার দেখুন — ৪ ডিসেম্বর"] and "দাগ কমছে। ৪ ডিসেম্বর, ক্ষেত আবার" in spoken()
    assert "লিটার" not in tap(m)


# ---- The day is always said ----

@pytest.mark.parametrize("said, days, right", [
    ("আজই স্প্রে করুন", 0, True), ("আগামীকাল দেখুন", 1, True), ("কালই দেখুন", 1, True), ("গতকাল দেখেছেন", 1, False), ("সকালে দেখুন", 1, False),
    ("তিন দিন পরে দেখুন", 3, True), ("৩ দিন পর দেখুন", 3, True), ("পাঁচ দিন পরে দেখুন", 3, False), ("এক সপ্তাহ পরে দেখুন", 7, True),
    ("৪ ডিসেম্বর দেখুন", 3, True), ("৫ ডিসেম্বর দেখুন", 3, False), ("আজ দেখুন", 3, False), ("দেখুন", 0, False), ("তিন দিন আগে", 3, False)])
def test_the_right_day_is_recognised(said, days, right):
    assert advisor.says_day(said, DAY + timedelta(days=days), DAY) == right


@pytest.mark.parametrize("speak", ["দাগ কমছে।", "দাগ কমছে। ক্ষেত দেখুন।", "দাগ কমছে। পাঁচ দিন পরে দেখুন।", "কাল ক্ষেত দেখুন।", "", "দাগ কমছে। আজ দেখুন।"])
@pytest.mark.parametrize("step", ["ক্ষেত দেখুন", "ক্ষেত " * 35])
def test_the_first_voice_note_says_the_right_day_whatever_gemini_said(speak, step):
    voice = advisor.Answer("ক", step.strip(), DAY + timedelta(days=3), speak=speak).voice(DAY)
    assert "৪ ডিসেম্বর" in voice and not re.search("পাঁচ দিন|কাল|আজ", voice) and len(voice) <= 150
    assert ("দাগ কমছে" in voice) == ("দাগ কমছে" in speak)


def test_a_spoken_spray_without_its_day_or_with_a_wrong_one_is_replaced():
    for speak in ("ঝলসা রোগ হয়েছে। স্প্রে করুন।", "ঝলসা রোগ হয়েছে। তিন দিন পরে স্প্রে করুন।"):
        assert spray(speak=speak).voice(DAY).startswith("ঝলসা রোগ মনে হচ্ছে, আজ, ১ ডিসেম্বর স্প্রে করুন।")


@pytest.mark.parametrize("answer", [advisor.fallback(DAY), photo.ask_again(DAY), *(photo.ask_to_confirm(k, DAY) for k in T), storm.plan([], None, DAY),
                                    mandi.alert(mandi.big_moves(), "ক", DAY)])
def test_the_apps_own_answers_say_the_day_and_are_never_shortened(answer):
    assert answer.speak in answer.voice(DAY) and advisor.says_day(answer.speak, answer.when, DAY) and len(answer.voice(DAY)) <= 150
    assert 0 < len(answer.details(DAY)) <= 350


# ---- The button ----

def test_the_audio_is_made_once_and_sent_again_on_later_taps(farmer):
    m = send(message())
    first = message()
    first.reply_voice.return_value = SimpleNamespace(voice=SimpleNamespace(file_id="FILE"))
    token = m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    query = SimpleNamespace(data=token, message=first, answer=AsyncMock())
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER))

    async def twice_at_once():
        await asyncio.gather(bot.tell_more(update, None), bot.tell_more(update, None))
    asyncio.run(twice_at_once())
    assert bot.speech.speak.await_count == 2  # the reply itself, then the details once
    assert [c.args[0] for c in first.reply_voice.await_args_list] == [b"OggS", "FILE"]
    assert tap(m) == "" and tap.message.reply_voice.await_args.args[0] == "FILE"


def test_each_reply_keeps_its_own_details(farmer):
    old = send(message())
    bot.advisor.advise.return_value = spray("sheath_blight")
    new = send(message())
    assert T["blast"]["product_bn"] in tap(old) and T["sheath_blight"]["product_bn"] in tap(new)


def refused(m, user=USER, because=bot.OLD_DETAILS):
    return tap(m, user) == "" and texts(tap.message) == [because] and not tap.message.reply_voice.await_count


def test_nobody_else_can_open_a_reply(farmer):
    state.set_consent(77, True)
    state.set_today(77, DAY)  # so that the date is not what stops them
    assert refused(send(message()), user=77)


def test_a_dose_is_only_for_its_own_day(farmer):
    m = send(message())
    state.set_today(USER, DAY + timedelta(days=1))
    assert refused(m)
    state.set_today(USER, DAY)
    assert not refused(m)


def test_a_dose_is_not_read_out_once_a_storm_alert_has_come(farmer):
    m = send(message())
    state.set_storm_alert(USER, DAY)
    assert refused(m)


def test_other_advice_can_still_be_heard_the_next_day(farmer):
    bot.advisor.advise.return_value = advisor.Answer("দাগ কমছে।", "দেখুন", DAY)
    m = send(message())
    state.set_today(USER, DAY + timedelta(days=1))
    assert "দাগ কমছে।" in tap(m)


def test_forget_and_a_restart_leave_nothing_to_hear(farmer):
    m = send(message())
    query = SimpleNamespace(data="forget:yes", message=message(), answer=AsyncMock(), edit_message_text=AsyncMock())
    asyncio.run(bot.pressed(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER)), None))
    assert not bot.kept and refused(m, because=bot.ASK_CONSENT)
    state.set_consent(USER, True)
    assert refused(m)  # as after a restart, when the memory of the process is empty


def test_replies_are_never_written_to_disk(farmer):
    send(message())
    data = b"".join(p.read_bytes() for p in state.PATH.parent.glob(f"{state.PATH.name}*"))
    assert "সুশীল".encode() in data and "ব্যবস্থা".encode() not in data and b"Tebuconazole" not in data and "দস্তানা".encode() not in data


def test_only_the_latest_replies_are_kept(farmer, monkeypatch):
    monkeypatch.setattr(bot, "MAX_KEPT", 2)
    first, *_, last = [send(message()) for _ in range(3)]
    assert len(bot.kept) == 2 and refused(first) and not refused(last)


def test_the_button_reaches_its_handler(farmer):
    from pathlib import Path
    [pattern] = re.findall(r'CallbackQueryHandler\(tell_more, pattern=r"(.*?)"', Path(bot.__file__).read_text("utf-8"))
    data = send(message()).reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    assert re.match(pattern, data) and len(data.encode()) <= 64


# ---- Nothing is lost when the voice fails, or with /lite ----

@pytest.mark.parametrize("trouble", [speech.SpeechError("HTTP 402"), speech.SpeechOffline("ReadTimeout")])
def test_without_speech_the_whole_advice_is_written(farmer, monkeypatch, trouble):
    m = send(message())
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(side_effect=trouble))
    tap(m)
    assert T["blast"]["dose_bn"] in texts(tap.message)[-1] and T["blast"]["safety_bn"] in texts(tap.message)[-1]
    m = send(message())
    assert T["blast"]["dose_bn"] in texts(m)[-1] and T["blast"]["safety_bn"] in texts(m)[-1] and not any("🏪" in t for t in texts(m))


def test_when_telegram_refuses_the_voice_note_the_whole_advice_is_written(farmer):
    m = message()
    m.reply_voice.side_effect = BadRequest("Voice_messages_forbidden")
    assert T["blast"]["dose_bn"] in texts(send(m))[-1]


def test_the_farmer_is_told_once_when_the_card_cannot_be_sent(farmer):
    m = message()
    m.reply_text.side_effect = lambda text, **_: (_ for _ in ()).throw(TimedOut()) if "🏪" in text else None
    assert texts(send(m))[-1] == NETWORK and texts(m).count(NETWORK) == 1 and not any(t.startswith("👉") for t in texts(m))


def test_lite_gets_everything_in_one_text(farmer):
    m = send(message())
    assert tap(m)  # the audio exists, and is still not sent once they chose /lite
    state.set_lite(USER, True)
    tap(m)
    assert T["blast"]["dose_bn"] in texts(tap.message)[0] and not tap.message.reply_voice.await_count  # a button from before
    m = send(message())
    [text] = texts(m)
    for part in (T["blast"]["dose_bn"], T["blast"]["product"], T["blast"]["safety_bn"], "৫২ গ্রাম", "👉 পরের কাজ: আজ, ১ ডিসেম্বর"):
        assert part in text
    assert not m.reply_voice.await_count and "reply_markup" not in m.reply_text.await_args.kwargs


# ---- /memory ----

LINES = ["আপনার নদীর ধারের জমিতে ধান আছে।", "১০ সেপ্টেম্বর আপনি প্রপিকোনাজোল স্প্রে করেছেন।"]


def open_diary(monkeypatch, diary):
    monkeypatch.setattr(bot.memory, "context", lambda _: "notes")
    monkeypatch.setattr(bot.advisor, "in_bengali", AsyncMock(return_value=diary))
    m = message("/memory")
    asyncio.run(bot.show_memory(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m


def test_memory_is_a_spoken_summary_and_one_line(farmer, monkeypatch):
    state.set_next(USER, DAY + timedelta(days=3), "look")
    m = open_diary(monkeypatch, advisor.Diary(LINES, "নদীর ধারে ধান। শেষ স্প্রে ১০ সেপ্টেম্বর, প্রপিকোনাজোল।"))
    assert spoken().startswith("সুশীল বিশ্বাস, খাতায় আছে: নদীর ধারে ধান। শেষ স্প্রে ১০ সেপ্টেম্বর, প্রপিকোনাজোল।") and len(spoken()) <= 150
    assert texts(m) == [f"👉 {bot.DUE['look']} — ৪ ডিসেম্বর"]
    assert tap(m) == " ".join(LINES)
    state.set_lite(USER, True)
    m = open_diary(monkeypatch, advisor.Diary(LINES, "ধান।"))
    assert all(f"• {line}" in texts(m)[0] for line in LINES) and not m.reply_voice.await_count


def test_a_long_diary_says_where_the_rest_is():
    said = bot._read_out([f"{i} নম্বর জমিতে ধান আছে আর এখন ভালো আছে।" for i in range(30)])
    assert len(said) <= 350 and said.endswith(bot.MORE_IN_LITE) and said.startswith("0 নম্বর")


@pytest.mark.parametrize("due, kind, line", [
    (None, None, f"👉 {guardrails.DEFAULT_STEP} — ৪ ডিসেম্বর"), (DAY - timedelta(days=5), "look", f"👉 {bot.DUE['look']} — আজ, ১ ডিসেম্বর"),
    (DAY + timedelta(days=1), "spray", f"👉 {bot.DUE['spray']} — আগামীকাল, ২ ডিসেম্বর")])
def test_the_line_under_memory(farmer, due, kind, line):
    if due:
        state.set_next(USER, due, kind)
    assert bot._due_line(USER, DAY) == line and "স্প্রে করুন" not in line  # the diary itself never tells anyone to spray


@pytest.mark.parametrize("said, kept", [("নদীর ধারে ধান।", True), ("নদীর ধারে ধান", True), ("শেষ স্প্রে ১২ সেপ্টেম্বর।", False), ("", False),
                                        ("Rice by the river.", False), ("ধান " * 40, False)])
def test_geminis_summary_is_used_only_when_it_fits_and_invents_no_number(said, kept):
    short = advisor._short(said, LINES)
    assert len(short) <= advisor.MAX_SHORT and (short.startswith("নদীর ধারে ধান।") if kept else short == " ".join(LINES))


# ---- The worker's alert ----

@pytest.mark.parametrize("plot", ["নদীর ধারের জমি", "ক" * 40])
def test_the_longest_alert_is_heard_whole_with_every_sourced_step(plot):
    view = village.View(1, "বর্ষা বিশ্বাস", [storm.Plot(plot, advisor.Record(DAY, "x", words="গত বছর ডুবে গিয়েছিল")), storm.Plot("আরেকটা জমি")])
    words = "ঝ" * guardrails.MAX_ALERT
    said = village.storm_alert(view, "ক গ্রাম", words, DAY).details(DAY)
    assert f"“{words}”" in said and len(said) <= 350 and all(storm.STEPS[s]["do_bn"] in said for s in ("drain", "harvest", "delay"))
