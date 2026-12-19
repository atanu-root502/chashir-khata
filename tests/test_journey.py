"""Live: the demo story. Leaf spots on day 0, the farmer sprays, and day 10 picks up from memory."""
import asyncio
from datetime import date

import pytest

import advisor
import memory
import speech

pytestmark = pytest.mark.live
DAY_0, DAY_10 = date(2026, 9, 10), date(2026, 9, 20)


def say(user, words, day):
    """One bot turn without Telegram: recall, advise, save the farmer's words, and let Geniffy learn."""
    answer = asyncio.run(advisor.advise(memory.recall(user, words), words, day))
    assert answer.advice != advisor.FALLBACK_ADVICE, "both Gemini attempts failed"
    print(f"\n[{day}] farmer: {words}\n  bot: {answer.spoken(day)}")
    source = memory.remember(user, words, day)
    memory.space_for(user).sources.wait(source.id)
    return answer


def test_ten_days_later(farmer):
    first = say(farmer, "আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় ছোট গোল তিলের মতো বাদামি দাগ, "
                        "মাঝখানটা ধূসর, চারপাশে হলুদ। অনেক পাতায় ছড়িয়েছে, এখনও কোনো স্প্রে করিনি।", DAY_0)
    assert first.treatment and "brown_spot" in first.treatment["id"]
    assert "স্প্রে" in first.next_step
    say(farmer, f"আজ নদীর ধারের জমিতে {first.treatment['product_bn']} স্প্রে করেছি।", DAY_0)

    later = say(farmer, "নতুন পাতায় আর দাগ নেই, ধান ভালো দেখাচ্ছে। এবার কী করব?", DAY_10)
    assert "স্প্রে" in later.advice  # it remembers the spray; the farmer did not mention it
    assert later.treatment is None and later.when >= DAY_10


def test_a_new_crop_is_noticed_and_corrected(farmer):
    say(farmer, "আমার নদীর ধারের জমিতে স্বর্ণ ধান লাগিয়েছি।", DAY_0)
    words = "ধান কেটে ফেলেছি। নদীর ধারের জমিতে এখন ধান নেই, আলু লাগিয়েছি।"
    answer = asyncio.run(advisor.advise(memory.recall(farmer, words), words, DAY_10))
    assert answer.changed in ("crop", "season") and answer.old_fact
    assert memory.correct(farmer, answer.old_fact, words, DAY_10)
    memory.remember(farmer, words, DAY_10)
    for source in memory.space_for(farmer).sources.list().sources:
        memory.space_for(farmer).sources.wait(source.id)

    shown = asyncio.run(advisor.in_bengali(memory.context(farmer)))
    print("\n/memory:\n" + (shown or "none"))
    assert shown and "আলু" in shown


def test_voice_round_trip():
    try:
        ogg = asyncio.run(speech.speak("আমার ধানের পাতায় বাদামি দাগ দেখা যাচ্ছে।"))
        words = asyncio.run(speech.transcribe(ogg))
    except speech.SpeechError as e:
        if "HTTP 402" in str(e):
            pytest.skip("VOICE NOT TESTED: the Sarvam account has no credits")
        raise
    assert ogg[:4] == b"OggS" and "ধান" in words
