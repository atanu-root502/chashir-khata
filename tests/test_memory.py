"""Live: the brief's test (write, wait, find in the briefing, erase), plus separation and correction."""
import re
from datetime import date

import pytest

from src.memory import memory

pytestmark = pytest.mark.live
DAY = date(2026, 12, 1)


def learn(user, words):
    source = memory.remember(user, words, DAY)
    assert memory.space_for(user).sources.wait(source.id).status == "learned"


def test_write_wait_recall_erase(farmer):
    learn(farmer, "আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান আছে। আজ প্রপিকোনাজল স্প্রে করেছি।")
    notes = memory.recall(farmer, "ধানের পাতায় দাগ")
    assert "2026-12-01" in notes and ("propiconazole" in notes.lower() or "প্রপিকোনাজল" in notes)
    assert memory.recall(f"{farmer}_neighbour", "ধান") == memory.NOTHING_KNOWN  # never mixes farmers

    memory.forget(farmer)
    assert memory.recall(farmer, "ধান") == memory.NOTHING_KNOWN


def test_correct_replaces_the_old_fact(farmer):
    learn(farmer, "আমার নদীর ধারের জমিতে ধান লাগিয়েছি।")
    facts = memory.space_for(farmer).memories.list().memories
    old = next(m for m in facts if "rice" in m.text.lower() or "paddy" in m.text.lower() or "ধান" in m.text)
    assert memory.correct(farmer, old.text, "নদীর ধারের জমিতে এখন ধান নয়, আলু আছে।", date(2026, 12, 5))
    assert old.id not in [m.id for m in memory.space_for(farmer).memories.list().memories]


def test_correct_leaves_memory_alone_without_a_clear_match(farmer):
    learn(farmer, "আমার দুই বিঘা জমি আছে।")
    assert not memory.correct(farmer, "The tractor is blue", "আলু লাগিয়েছি", DAY)


def test_a_changed_name_replaces_the_old_one(farmer):
    learn(farmer, memory.name_fact("সুশীল বিশ্বাস"))
    learn(farmer, "আমার ছেলের নাম সুমন, সে আমার সঙ্গে জমিতে কাজ করে।")
    assert memory.correct_name(farmer, "সুশীল বিশ্বাস", "সুশীল কুমার বিশ্বাস", DAY)
    learn(farmer, memory.name_fact("সুশীল কুমার বিশ্বাস"))
    for source in memory.space_for(farmer).sources.list().sources:
        memory.space_for(farmer).sources.wait(source.id)
    facts = " ".join(m.text for m in memory.space_for(farmer).memories.list().memories)
    print("\n" + facts)
    assert "Kumar" in facts and not re.search(r"Su\w+ Biswas", facts) and "Suman" in facts  # the old name is gone
