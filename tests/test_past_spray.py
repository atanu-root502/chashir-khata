"""Offline: naming a past spray. Gemini points at a line in memory, and code reads the medicine from it."""
import asyncio
from datetime import date
from types import SimpleNamespace

import pytest
from geniffy import GeniffyError

from src.app import bot
from src.memory import memory
from src.server import advisor

DAY = date(2026, 9, 20)
FACT = "The user sprayed a mix of azoxystrobin and tricyclazole medicine on the field by the river."
WORDS = "আজ নদীর ধারের জমিতে অ্যাজক্সিস্ট্রবিন আর ট্রাইসাইক্লাজোল মেশানো ওষুধ স্প্রে করেছি।"
NAME = advisor.TREATMENTS["brown_spot"]["product_bn"]
RAW = {"advice": "দাগ কমেছে, ভালো খবর।", "speak": "দাগ কমেছে। পাঁচ দিন পরে ক্ষেত দেখুন।", "next_step": "ক্ষেত আবার দেখুন",
       "when": "2026-09-25", "diagnosis_id": "unknown", "confidence": "low"}


def ask(picked, *lines, **extra):
    notes = "What is known (facts):\n" + "\n".join(f"- {x}" for x in lines)
    return advisor.check(RAW | {"spray_fact": picked} | extra, DAY, memory=notes)


@pytest.mark.parametrize("picked", [FACT, f"[2026-09-10] {FACT}", f"- [2026-09-10] {FACT}"])
def test_the_medicine_and_date_are_in_the_voice_and_the_text(picked):
    answer = ask(picked, f"[2026-09-10] {FACT}")
    answer.sprayed.words = WORDS
    assert answer.voice(DAY).startswith(f"খাতায় আছে, ১০ সেপ্টেম্বর: {NAME}।")
    assert len(answer.voice(DAY)) <= advisor.MAX_SPOKEN and answer.voice(DAY).endswith(advisor.DETAILS)
    assert f"📒 আপনার খাতায়, ১০ সেপ্টেম্বর: {NAME}। “{WORDS}”" in answer.text(DAY)


def test_the_farmers_own_line_works_before_geniffy_has_learned_it():
    answer = ask(WORDS, f'The user: "[2026-09-10] {WORDS}"')
    assert answer.sprayed.words == WORDS and answer.sprayed.medicine_bn == NAME


def test_every_agronomy_json_product_is_recognised():
    for t in advisor.TREATMENTS.values():
        fact = "The user sprayed " + t["product"] + " on the rice field."
        assert ask(fact, f"[2026-09-10] {fact}").sprayed.medicine_bn == t["product_bn"]


@pytest.mark.parametrize("fact", ["The user sprayed tricyclazole on the rice.",  # only half of the mixture
                                  "The user sprayed propiconazole and tricyclazole on the rice.",
                                  "The user sprayed a blue medicine on the rice."])
def test_other_medicines_are_shown_only_in_the_farmers_words(fact):
    answer = ask(fact, f"[2026-09-10] {fact}")
    assert answer.sprayed.medicine_bn == "" and "খাতায়" not in answer.voice(DAY) + answer.text(DAY)
    answer.sprayed.words = "আজ ওষুধ স্প্রে করেছি।"
    assert "“আজ ওষুধ স্প্রে করেছি।”" in answer.text(DAY)


@pytest.mark.parametrize("picked, line", [
    (FACT, "[2026-09-10] The user grows rice."), ("", f"[2026-09-10] {FACT}"), ("spray", f"[2026-09-10] {FACT}"),
    ("The user grows Swarna rice.", "[2026-09-10] The user grows Swarna rice."), (FACT, f"[2026-09-21] {FACT}"),
])
def test_a_line_that_is_not_a_past_spray_in_memory_is_ignored(picked, line):
    assert ask(picked, line).sprayed is None


def test_gemini_still_cannot_name_a_chemical_itself():
    with pytest.raises(advisor.BadAnswer):
        ask(FACT, f"[2026-09-10] {FACT}", advice=f"আপনি {NAME} দিয়েছিলেন।")


def test_the_farmers_sentence_is_looked_up_and_a_failure_is_harmless(monkeypatch):
    quote = SimpleNamespace(memory=SimpleNamespace(quote=f"[2026-09-10] {WORDS}"))
    space = SimpleNamespace(search=lambda *_, **__: [SimpleNamespace(id=1, text=FACT)],
                            memories=SimpleNamespace(get=lambda _: quote))
    monkeypatch.setattr(memory, "space_for", lambda _: space)
    chat, spray = bot.Exchange(None), advisor.Record(date(2026, 9, 10), FACT, NAME)
    asyncio.run(bot._add_farmer_words(chat, 1, spray))
    assert spray.words == WORDS

    def down(*_):
        raise GeniffyError("down", request_id="req_1")
    monkeypatch.setattr(bot.memory, "farmer_words", down)
    spray.words = ""
    asyncio.run(bot._add_farmer_words(chat, 1, spray))
    assert spray.words == ""
