"""Offline: when a spray is saved, the bot writes first on the follow-up day, by name, and asks how the spots are.

The demo clock moves the day; on the real clock it waits for daytime. The medicine and the date come from the farmer's
own words in memory, read again on the day, and the bot's own message is never stored.
"""
import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import Forbidden

from src.app import bot
from src.memory import memory
from src.server import guardrails, speech, state
from test_advice import DAY, RAW, USER, farm, message, say, spoken  # noqa: F401
from test_bot import fresh_locks  # noqa: F401

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy

SPRAYED = "আজ নদীর ধারের জমিতে অ্যাজক্সিস্ট্রবিন আর ট্রাইসাইক্লাজোল মেশানো ওষুধ স্প্রে করেছি।"
MEDICINE = "অ্যাজক্সিস্ট্রবিন আর ট্রাইসাইক্লাজোল মেশানো ওষুধ"
NOTED = dict(RAW, diagnosis_id="unknown", confidence="low", speak="ঠিক আছে, লিখে রাখলাম।",
             next_step="ক্ষেত দেখে জানান", when="2026-09-20")


@pytest.fixture
def phone(monkeypatch, farm):
    farm.raw = NOTED
    w = SimpleNamespace(sent=AsyncMock(return_value=SimpleNamespace(delete=AsyncMock())),
                        voice=AsyncMock(return_value=SimpleNamespace(voice=SimpleNamespace(file_id="x"))), farm=farm)
    w.bot = SimpleNamespace(send_message=w.sent, send_voice=w.voice)
    return w


def set_date(w, day: str):
    m = message("")
    asyncio.run(bot.set_date(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)),
                             SimpleNamespace(args=[day], bot=w.bot)))
    return m


def pushed(w) -> list[str]:
    return [c.args[1] for c in w.sent.await_args_list if c.args[0] == USER]


def due() -> tuple[str | None, str | None]:
    p = state.profile(USER)
    return p["follow_up_on"], p["follow_up_spray"]


# ---- Planned when the spray is saved ----

def test_a_reported_spray_plans_the_follow_up_ten_days_on(phone):
    say(SPRAYED)
    assert due() == ("2026-09-20", "2026-09-10")


def test_the_day_comes_from_the_farmers_words(phone):
    say("৩ দিন আগে নদীর ধারের জমিতে ওষুধ স্প্রে করেছি।")
    assert due() == ("2026-09-17", "2026-09-07")


@pytest.mark.parametrize("words", ["কবে স্প্রে করব?", "নদীর ধারের জমিতে স্প্রে করিনি।", "পাতায় দাগ দেখছি।",
                                   "১২ দিন আগে স্প্রে করেছি।", "গত বছর স্প্রে করেছিলাম।"])
def test_no_spray_or_one_too_old_plans_nothing(phone, words):
    say(words)
    assert due() == (None, None)


def test_a_newer_spray_moves_the_follow_up(phone):
    say(SPRAYED)
    state.set_today(USER, date(2026, 9, 14))
    say("আজ আবার নদীর ধারের জমিতে ওষুধ স্প্রে করেছি।")
    assert due() == ("2026-09-24", "2026-09-14")


# ---- Sent on the day ----

def test_on_the_day_the_bot_writes_first_by_name_with_the_record_from_memory(phone):
    say(SPRAYED)
    speech.speak.reset_mock()
    set_date(phone, "2026-09-20")
    first = spoken()
    assert first.startswith(f"সুশীল, ১০ দিন আগে, ১০ সেপ্টেম্বর, {MEDICINE} স্প্রে করেছিলেন।") and bot.HOW_IS_IT_SHORT in first
    assert len(first) <= guardrails.MAX_SPOKEN
    phone.voice.assert_awaited()
    [line] = pushed(phone)
    assert line == f"👉 {bot.FOLLOW_UP_STEP} — আজ, ২০ সেপ্টেম্বর"
    assert due() == (None, None) and state.profile(USER)["next_due"] == "2026-09-20"


def test_it_is_sent_once(phone):
    say(SPRAYED)
    set_date(phone, "2026-09-20")
    assert not asyncio.run(bot.follow_up(phone.bot, USER))
    set_date(phone, "2026-09-21")
    assert len(pushed(phone)) == 1


def test_before_the_day_nothing_is_sent(phone):
    say(SPRAYED)
    set_date(phone, "2026-09-19")
    assert not pushed(phone) and due() == ("2026-09-20", "2026-09-10")


def test_a_late_day_still_asks_within_the_follow_up_window(phone):
    say(SPRAYED)
    set_date(phone, "2026-09-25")
    assert spoken().startswith("সুশীল, ১৫ দিন আগে, ১০ সেপ্টেম্বর")


def test_too_late_to_help_cancels_it(phone):
    say(SPRAYED)
    set_date(phone, "2026-10-20")  # 40 days after the spray
    assert not pushed(phone) and due() == (None, None)


def test_in_lite_mode_it_is_one_text_by_name_with_the_farmers_own_sentence(phone):
    state.set_lite(USER, True)
    say(SPRAYED)
    phone.voice.reset_mock()
    set_date(phone, "2026-09-20")
    [text] = pushed(phone)
    assert text.startswith(f"সুশীল, ১০ দিন আগে, ১০ সেপ্টেম্বর, {MEDICINE} স্প্রে করেছিলেন।")
    assert f"“{SPRAYED}”" in text and text.rstrip().endswith(f"{bot.FOLLOW_UP_STEP}।") and not phone.voice.await_count


def test_the_details_quote_the_farmers_own_words(phone):
    say(SPRAYED)
    set_date(phone, "2026-09-20")
    kept = list(bot.kept.values())[-1]  # the button on the bot's own message
    assert f"১০ সেপ্টেম্বর বলেছেন: “{SPRAYED}”" in kept.reply.more


def test_the_bots_message_is_never_stored(phone):
    say(SPRAYED)
    before = memory.everything_said(USER)
    set_date(phone, "2026-09-20")
    assert memory.everything_said(USER) == before and not any(bot.HOW_IS_IT in s.words for s in before)


def test_after_forget_or_no_consent_nothing_is_sent(phone):
    say(SPRAYED)
    state.set_consent(USER, False)
    set_date(phone, "2026-09-20")
    assert not pushed(phone)
    state.set_consent(USER, True)
    memory.forget(USER)  # the record is gone, so there is nothing to ask about
    assert not asyncio.run(bot.follow_up(phone.bot, USER)) and due() == (None, None)


def test_an_unknown_medicine_is_called_just_ওষুধ(phone):
    say("আজ নদীর ধারের জমিতে একটা ওষুধ স্প্রে করেছি।")
    set_date(phone, "2026-09-20")
    assert spoken().startswith(f"সুশীল, ১০ দিন আগে, ১০ সেপ্টেম্বর, ওষুধ স্প্রে করেছিলেন। {bot.HOW_IS_IT}")


def test_a_long_name_still_leads_and_the_message_fits(phone):
    state.set_name(USER, "শ্রীমতী অন্নপূর্ণা চট্টোপাধ্যায়")
    say(SPRAYED)
    set_date(phone, "2026-09-20")
    first = spoken()
    assert first.startswith("শ্রীমতী অন্নপূর্ণা চট্টোপাধ্যায়, ") and bot.HOW_IS_IT_SHORT in first and len(first) <= guardrails.MAX_SPOKEN


def test_a_blocked_bot_cancels_it(phone):
    say(SPRAYED)
    phone.voice.side_effect = Forbidden("blocked")
    phone.sent.side_effect = Forbidden("blocked")
    set_date(phone, "2026-09-20")
    assert due() == (None, None)


def test_the_farmers_answer_gets_the_ten_day_check(phone):
    say(SPRAYED)
    set_date(phone, "2026-09-20")
    phone.farm.raw = dict(NOTED, speak="দাগ কমেছে, ভালো খবর।", next_step="তিন দিন পরে আবার দেখুন", when="2026-09-23")
    say("দাগ এখন কমেছে।")
    assert "Last spray done on 2026-09-10, 10 days before today" in phone.farm.asked[-1].system
    assert spoken().startswith(f"সুশীল, খাতায় আছে, ১০ সেপ্টেম্বর: {MEDICINE}।")


# ---- The real clock ----

@pytest.fixture
def real_clock(phone):
    today = datetime.now(state.INDIA).date()
    memory.remember(USER, SPRAYED, today - timedelta(days=10))
    state.set_today(USER, None)
    state.set_follow_up(USER, today, today - timedelta(days=10))
    return today


def test_on_the_real_clock_it_goes_out_by_day(real_clock, phone, monkeypatch):
    monkeypatch.setattr(bot, "WRITE_FIRST", range(24))
    assert asyncio.run(bot.follow_up(phone.bot, USER)) and len(pushed(phone)) == 1


def test_at_night_it_waits_for_the_morning(real_clock, phone, monkeypatch):
    monkeypatch.setattr(bot, "WRITE_FIRST", range(0))
    assert not asyncio.run(bot.follow_up(phone.bot, USER)) and due()[0] == real_clock.isoformat()


def test_the_ticker_sends_what_is_due(real_clock, phone, monkeypatch):
    monkeypatch.setattr(bot, "WRITE_FIRST", range(24))
    monkeypatch.setattr(bot, "TICK", 0.01)

    async def run():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(bot._tick(phone.bot), 0.3)
    asyncio.run(run())
    assert len(pushed(phone)) == 1 and due() == (None, None)


def test_memory_down_on_the_day_tries_again_later(real_clock, phone, monkeypatch):
    monkeypatch.setattr(bot, "WRITE_FIRST", range(24))
    monkeypatch.setattr(memory, "said_about", lambda *a: (_ for _ in ()).throw(memory.GeniffyError("down")))
    assert not asyncio.run(bot.follow_up(phone.bot, USER)) and due()[0] == real_clock.isoformat()
