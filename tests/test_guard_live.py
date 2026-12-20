"""Live: the spray guard step of the demo. Real Geniffy, real Gemini, a synthetic farmer."""
import asyncio
from datetime import date

import pytest

from src.memory import memory
from src.server import advisor, guard

pytestmark = pytest.mark.live
NAMES = ("নদীর ধারের জমি", "রাস্তার পাশের জমি")


def turn(farmer, words, day):
    notes = memory.recall(farmer, words)
    draft = asyncio.run(advisor.advise(notes, words, day, plot_names=NAMES))
    answer = guard.check(draft, words, notes, memory.said_about(farmer, guard.TOPICS, guard.RELEVANT), NAMES, day)
    chosen = (draft.treatment or draft.held or {}).get("id")
    print(f"\n[{day}] {words}\nGemini chose: {chosen}, last spray: {draft.last_spray}\nvoice: {answer.voice(day)}\ntext:\n{answer.text(day)}")
    return answer


def test_a_second_spray_and_a_near_harvest_are_refused(farmer):
    words = "আজ রাস্তার পাশের জমিতে প্রপিকোনাজোল স্প্রে করেছি।"
    source = memory.remember(farmer, words, date(2026, 9, 20))
    memory.space_for(farmer).sources.wait(source.id)
    signs = "জলের কাছে খোলে সাপের চামড়ার মতো ছোপ, নিচ থেকে ওপরে উঠছে।"

    day = date(2026, 9, 23)
    again = turn(farmer, f"রাস্তার পাশের জমিতে {signs} আবার স্প্রে করব?", day)
    refused = "আপনি ২০ সেপ্টেম্বর তারিখে প্রপিকোনাজোল দিয়েছেন, ৩০ সেপ্টেম্বর এর আগে আবার দেবেন না।"
    assert refused in again.voice(day) and refused in again.text(day) and again.treatment is None

    other = turn(farmer, f"নদীর ধারের জমিতে {signs} আগে কোনো স্প্রে করিনি। কী করব?", day)
    assert "এর আগে আবার দেবেন না" not in other.text(day)

    near = turn(farmer, f"নদীর ধারের জমিতে {signs} ধান কাটব ১৫ দিন পরে। স্প্রে করব?", day)
    assert near.treatment is None and "১৫ দিন বাকি" in near.voice(day)
