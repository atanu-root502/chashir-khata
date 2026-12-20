"""Live: one spray answer, its button, the spray guard and /memory as a farmer hears and reads them. Real Gemini, Sarvam
and Geniffy; only Telegram is fake. The farmer is synthetic and erased afterwards."""
import asyncio
import re
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app import bot
from src.memory import memory
from src.server import advisor, guardrails, speech, state
from test_bot import WAIT, message
from test_bot import texts as all_texts

pytestmark = pytest.mark.live
FARMER, DAY = -990000000003, date(2026, 9, 10)
ASK = ("আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় ছোট গোল তিলের মতো বাদামি দাগ, মাঝখানটা ধূসর, চারপাশে হলুদ। "
       "অনেক পাতায় ছড়িয়েছে, এখনও স্প্রে করিনি।")


def texts(m):
    return [t for t in all_texts(m) if t != WAIT]  # a slow network may add "please wait"


def test_minimal_reading_end_to_end(monkeypatch):
    said, real = [], speech.speak

    async def speak(text):
        ogg = await real(text)
        said.append(text)
        print(f"  🔊 {len(text)} characters, {guardrails.size(ogg)}: {text}")
        return ogg
    monkeypatch.setattr(bot.speech, "speak", speak)
    who = SimpleNamespace(id=FARMER)

    def run(handler, text="", **update):
        m = message(text)
        asyncio.run(handler(SimpleNamespace(message=m, effective_user=who, **update), None))
        print("  📄 " + "\n  📄 ".join(texts(m)))
        return m

    def tap(m):
        data = m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        run(bot.tell_more, callback_query=SimpleNamespace(data=data, message=message(), answer=AsyncMock()))
        return said[-1]

    try:
        state.set_consent(FARMER, True)
        state.set_name(FARMER, "সুশীল বিশ্বাস")
        state.set_today(FARMER, DAY)
        m = run(bot.heard, ASK)
        assert len(said) == 1 and len(said[0]) <= 150 and said[0].startswith("সুশীল বিশ্বাস, ") and advisor.GLOVES in said[0]
        assert "বাদামি দাগ" in said[0] and "লিটার" not in said[0]
        card, line = texts(m)
        assert card == "🏪 দোকানে দেখান: Azoxystrobin 16.7% + Tricyclazole 33.3% SC — ১৩০ মিলিলিটার"
        assert re.fullmatch(r"👉 [^\n]+ — [^\n]*\d+ [^\n]+", line)
        more = tap(m)
        assert len(more) <= 350 and "১৩০ লিটার জলে ১৩০ মিলিলিটার" in more and "২৪ দিনে নয়" in more and "দস্তানা-মুখোশ" in more

        run(bot.heard, "আজ নদীর ধারের জমিতে প্রপিকোনাজোল স্প্রে করেছি।")
        for source in memory.space_for(FARMER).sources.list().sources:
            memory.space_for(FARMER).sources.wait(source.id)
        state.set_today(FARMER, DAY + timedelta(days=3))
        m = run(bot.heard, "নদীর ধারের জমিতে জলের কাছে খোলে সাপের চামড়ার মতো ছোপ। আবার স্প্রে করব?")
        assert "২০ সেপ্টেম্বর এর আগে আবার দেবেন না" in said[-1] and len(texts(m)) == 1 and "লিটার" not in tap(m)

        m = run(bot.show_memory)
        assert said[-1].startswith("সুশীল বিশ্বাস, খাতায় আছে") and len(said[-1]) <= 150 and len(texts(m)) == 1
        assert "ধান" in tap(m) and len(said[-1]) <= 350
    finally:
        memory.forget(FARMER)
