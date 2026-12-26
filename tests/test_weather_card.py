"""Offline: /weather. Today's weather as a voice note, by name, then a 7-day card with one short line per day.

Open-Meteo and Sarvam are faked. The cases: voice and card, /lite text only, speech down, Open-Meteo down, 7 lines,
and the demo clock.
"""
import asyncio
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.app import bot
from src.server import advisor, guardrails, speech, state, weather
from test_advice import USER, message
from test_bot import fresh_locks  # noqa: F401
from test_weather import hourly, now, sky  # noqa: F401
from test_weather_days import with_days

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy

TODAY_SAID = "আজ গোসাবায় বৃষ্টি নেই, হাওয়া কম, ১৬ থেকে ২৬ ডিগ্রি। স্প্রে করার ভালো দিন।"


@pytest.fixture
def tts(monkeypatch):
    w = SimpleNamespace(speak=AsyncMock(return_value=b"OggS"))
    monkeypatch.setattr(speech, "speak", w.speak)
    return w


def ask(name: str | None = "সুশীল") -> SimpleNamespace:
    """Send /weather. Returns what was heard, played and written."""
    if name is not None:
        state.set_consent(USER, True)
        state.set_name(USER, name)
    m = message("/weather")
    asyncio.run(bot.show_weather(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    heard = [c.args[0] for c in speech.speak.await_args_list]
    texts = [c.args[0] for c in m.reply_text.await_args_list if c.args[0] != bot.PLEASE_WAIT]
    return SimpleNamespace(heard=heard, played=m.reply_voice.await_count, texts=texts, message=m)


def day(n: int) -> str:
    return weather.short_date(now().date() + timedelta(days=n))


def day_lines(text: str) -> list[str]:
    return [line for line in text.split("\n") if " · 🌧" in line]


# ---- Voice and card ----

def test_voice_for_today_by_name_then_the_card(tts, sky):
    sky.answer = with_days()
    got = ask()
    assert got.heard == [f"সুশীল, {TODAY_SAID}"] and len(got.heard[0]) <= guardrails.MAX_SPOKEN and got.played == 1
    [card] = got.texts
    lines = card.split("\n")
    assert lines[0] == "🌦️ গোসাবা, আগামী ৭ দিন" and lines[1] == weather.LEGEND == "🌧 বৃষ্টি মিমি · 💨 হাওয়া কিমি/ঘণ্টা · 🌡 তাপমাত্রা"
    assert lines[2] == f"{day(0)} · 🌧০ · 💨৮ · 🌡১৬–২৬°"


def test_the_voice_comes_before_the_card(tts, sky):
    sky.answer = with_days()
    order = []
    m = message("/weather")
    m.reply_voice.side_effect = lambda *a, **k: order.append("voice")
    m.reply_text.side_effect = lambda text, **k: order.append("card" if "🌦️" in text else text)
    asyncio.run(bot.show_weather(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    assert order == ["voice", "card"]


def test_seven_short_lines_without_the_year(tts, sky):
    sky.answer = with_days()
    lines = day_lines(ask().texts[0])
    assert len(lines) == 7 and lines[-1].startswith(f"{day(6)} · ")
    assert all(len(line) <= 32 for line in lines)  # one line on a phone
    assert not any(str(now().year) in line or advisor.bengali_number(now().year) in line for line in lines)
    assert not any(c in "".join(lines) for c in "0123456789")


def test_the_dates_are_short():
    assert weather.short_date(date(2026, 12, 27)) == "২৭ ডিসে" and weather.short_date(date(2026, 9, 3)) == "৩ সেপ্টে"


def test_the_spray_days_and_the_dated_step_stay_at_the_end(tts, sky):
    sky.answer = with_days(rain=(12.4, 0.2, 0, 3, 0, 0, 0), wind=(8, 8, 20, 8, 8, 8, 8))
    card = ask().texts[0]
    assert f"{day(0)} · 🌧১২ · " in card and f"{day(1)} · 🌧০.২ · " in card
    spray, step = card.split("\n")[-3], card.split("\n")[-1]
    assert spray == f"💧 স্প্রে করার মতো দিন: {day(1)}, {day(4)}, {day(5)}, {day(6)}"
    assert step == f"👉 স্প্রে দরকার হলে এই দিনে করুন — {advisor.bengali_day(now().date() + timedelta(days=1), now().date())}"


def test_every_day_fit_to_spray_is_said_in_two_words(tts, sky):
    sky.answer = with_days()
    assert "💧 স্প্রে করার মতো দিন: সব ৭ দিনই" in ask().texts[0]


def test_no_spray_day_says_so(tts, sky):
    sky.answer = with_days(rain=(5,) * 7)
    card = ask().texts[0]
    assert "💧 স্প্রে করার মতো দিন: আগামী ৭ দিনে নেই।" in card and card.split("\n")[-1].startswith("👉 আবার /weather দেখুন — আগামীকাল")


@pytest.mark.parametrize("days, said", [
    (dict(rain=(6,)), "আজ গোসাবায় ৬ মিলিমিটার বৃষ্টি হতে পারে, হাওয়া কম, ১৬ থেকে ২৬ ডিগ্রি। আজ স্প্রে করবেন না।"),
    (dict(wind=(22,)), "আজ গোসাবায় বৃষ্টি নেই, হাওয়া ঘণ্টায় ২২ কিলোমিটার পর্যন্ত, ১৬ থেকে ২৬ ডিগ্রি। জোর হাওয়ায় আজ স্প্রে করবেন না।"),
    (dict(hot=(37,), cool=(27,)), "আজ গোসাবায় বৃষ্টি নেই, হাওয়া কম, ২৭ থেকে ৩৭ ডিগ্রি। স্প্রে করলে ভোরে বা শেষ বিকেলে করুন।"),
])
def test_rain_wind_and_heat_change_what_is_said_about_today(tts, sky, days, said):
    sky.answer = with_days(**days)
    assert ask().heard == [f"সুশীল, {said}"]


def test_a_hot_spray_day_gets_the_heat_line_on_the_card(tts, sky):
    sky.answer = with_days(hot=(37, 36))
    assert "🌡 গরমের দিনে দুপুরে নয়, ভোরে বা শেষ বিকেলে স্প্রে করুন।" in ask().texts[0]


def test_without_a_name_or_consent_the_voice_has_no_name(tts, sky):
    sky.answer = with_days()
    got = ask(name=None)
    assert got.heard == [TODAY_SAID] and state.profile(USER) is None  # nothing stored


def test_a_long_name_still_leads_within_150(tts, sky):
    sky.answer = with_days(rain=(12.4,), wind=(22,))
    [said] = ask(name="ক" * advisor.MAX_NAME).heard
    assert said.startswith("ক" * advisor.MAX_NAME + ", ") and len(said) <= guardrails.MAX_SPOKEN


# ---- /lite, speech down, Open-Meteo down ----

def test_lite_sends_the_card_alone(tts, sky):
    state.set_consent(USER, True)
    state.set_lite(USER, True)
    sky.answer = with_days()
    got = ask()
    assert not got.heard and not got.played and len(got.texts) == 1 and len(day_lines(got.texts[0])) == 7


@pytest.mark.parametrize("trouble", [speech.SpeechOffline("down"), speech.SpeechError("bad")])
def test_speech_down_still_sends_the_card(tts, sky, trouble):
    tts.speak.side_effect = trouble
    sky.answer = with_days()
    got = ask()
    assert not got.played and len(got.texts) == 1 and len(day_lines(got.texts[0])) == 7
    assert bot.NETWORK_PROBLEM not in got.texts[0]


def test_a_voice_note_that_cannot_be_sent_still_leaves_the_card(tts, sky):
    from telegram.error import BadRequest
    sky.answer = with_days()
    m = message("/weather")
    m.reply_voice.side_effect = BadRequest("voice messages forbidden")
    asyncio.run(bot.show_weather(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    [card] = [c.args[0] for c in m.reply_text.await_args_list if c.args[0] != bot.PLEASE_WAIT]  # the wait is deleted
    assert len(day_lines(card)) == 7


@pytest.mark.parametrize("trouble", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"), ValueError("bad"), {}])
def test_open_meteo_down_gives_a_polite_text_and_no_voice(tts, sky, trouble):
    sky.answer = trouble
    got = ask()
    [text] = got.texts
    assert not got.heard and text.startswith(weather.NO_WEATHER) and text.split("\n")[-1].startswith("👉 আবার /weather লিখুন — আজ")


@pytest.mark.parametrize("broken", [None, {"time": ["x"]}, {"time": ["2026-12-26"], "temperature_2m_max": [30]}])
def test_a_broken_daily_part_keeps_the_hourly_warnings(tts, sky, broken):
    sky.answer = hourly(rain_in=2)
    if broken is not None:
        sky.answer["daily"] = broken
    forecast = asyncio.run(weather.forecast())
    assert forecast.days == [] and forecast.rain_at()
    assert not ask().heard  # nothing to say about today


# ---- The demo clock: never for /weather ----

def set_date(day: str) -> None:
    m = message(f"/date {day}")
    asyncio.run(bot.set_date(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)),
                             SimpleNamespace(args=[day], bot=None)))


def test_after_date_2026_09_10_weather_is_todays_real_voice_note_and_seven_real_days(tts, sky):
    state.set_consent(USER, True)
    state.set_name(USER, "সুশীল")
    set_date("2026-09-10")
    assert state.today(USER) == date(2026, 9, 10)  # the diary's clock is set
    sky.answer = with_days()
    got = ask(name=None)
    assert got.heard == [f"সুশীল, {TODAY_SAID}"] and got.played == 1 and len(sky.asked) == 1
    [card] = got.texts
    lines = day_lines(card)
    assert len(lines) == 7 and lines[0].startswith(f"{day(0)} · ") and lines[-1].startswith(f"{day(6)} · ")
    assert "সেপ্টে" not in card and "/date" not in card and "সেপ্টেম্বর" not in got.heard[0]  # nothing extra
    assert card.split("\n")[-1] == f"👉 স্প্রে দরকার হলে এই দিনে করুন — {advisor.bengali_day(now().date(), now().date())}"


def test_the_card_is_the_same_with_and_without_the_demo_clock(tts, sky):
    state.set_consent(USER, True)
    sky.answer = with_days(rain=(0, 4))
    without = ask(name=None)
    set_date("2026-09-10")
    with_clock = ask(name=None)
    assert with_clock.texts[-1] == without.texts[-1] and with_clock.heard[-1] == without.heard[-1]


def test_weather_demo_never_reaches_weather(tts, sky, monkeypatch):
    """WEATHER_DEMO is for the spray warnings and storm alerts. /weather asks Open-Meteo all the same."""
    monkeypatch.setenv("WEATHER_DEMO", "hot")
    sky.answer = with_days()
    got = ask()
    assert sky.asked and weather.DEMO_MARK not in got.texts[0] and got.heard == [f"সুশীল, {TODAY_SAID}"]


def test_weather_demo_still_drives_the_spray_warning(monkeypatch):
    monkeypatch.setenv("WEATHER_DEMO", "rain")
    fc = asyncio.run(weather.forecast(today=date(2026, 9, 10)))
    assert fc.demo and fc.rain_at() and asyncio.run(weather.forecast(live=True)) is None  # live: Open-Meteo (offline here)


def test_after_a_restart_the_demo_clock_is_still_ignored(tts, sky):
    """The demo date lives in state.sqlite3 and survives a restart; /weather keeps nothing in the process that matters."""
    state.set_consent(USER, True)
    set_date("2026-09-10")
    sky.answer = with_days()
    ask(name=None)
    weather.clear()  # a restart: no cached forecast, locks and kept replies gone
    bot.turn.clear()
    bot.kept.clear()
    got = ask(name=None)
    assert len(sky.asked) == 2 and state.today(USER) == date(2026, 9, 10)
    assert len(day_lines(got.texts[0])) == 7 and day_lines(got.texts[0])[0].startswith(f"{day(0)} · ")


def test_nothing_tells_the_farmer_to_type_date_off():
    from pathlib import Path
    code = Path(weather.__file__).read_text("utf-8")
    assert "/date off" not in code and "NO_DAY" not in code


# ---- The menu ----

def test_the_command_is_in_the_menu():
    assert ("weather", bot.show_weather, "আবহাওয়া ও স্প্রে করার দিন") in bot.COMMANDS
