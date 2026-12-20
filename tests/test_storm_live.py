"""Live: the storm step of the demo, with two plots and the one that never flooded told first."""
import asyncio
from datetime import date

import pytest

from src.memory import memory
from src.server import storm

pytestmark = pytest.mark.live
NEWS = "ঝড়ের খবর শুনেছি"


def test_the_riverside_plot_is_named_first(farmer):
    for words in ("আমার রাস্তার পাশের এক বিঘা আর নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান।",
                  "গত বছর আইলায় নদীর ধারের জমি ডুবে গিয়েছিল"):
        source = memory.remember(farmer, words, date(2026, 9, 10))
        memory.space_for(farmer).sources.wait(source.id)
    day = date(2026, 9, 20)
    notes = memory.recall(farmer, f"{storm.CUE}\n{NEWS}")
    said = memory.said_about(farmer, storm.TOPICS, storm.RELEVANT)
    assert any("নদীর ধার" in s.words for s in said), said  # the bot's own search finds the flood
    answer = asyncio.run(storm.prepare(notes, NEWS, day, plot_names=("রাস্তার পাশের জমি", "নদীর ধারের জমি"), said=said))
    assert answer and answer.flooded, notes
    answer.flooded.words = answer.flooded.words or memory.farmer_words(farmer, answer.flooded.fact)
    voice, text = answer.voice(day), answer.text(day)
    print(f"\nflood line: {answer.flooded.fact}\nvoice ({len(voice)}): {voice}\ntext:\n{text}")
    assert "নদীর ধার" in voice and "রাস্তা" not in voice and "নদীর ধার" in answer.line(day)
    assert text.index("নদীর ধার") < text.index("রাস্তা") and "আইলায়" in text and "৪৮" in voice
    assert asyncio.run(storm.prepare(notes, "গত মাসে ঝড়ে নদীর ধারের জমিতে জল ঢুকেছিল", day)) is None
