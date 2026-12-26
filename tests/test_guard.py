"""Offline: the spray guard. Whatever Gemini answers, code checks the farmer's own records before any dose goes out."""
import asyncio
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from geniffy import GeniffyError

from src.app import bot
from src.memory import memory
from src.server import advisor, guard
from src.memory.memory import Said
from test_bot import USER, message, press, send, texts, world, fresh_locks, tap  # noqa: F401

DAY = date(2026, 9, 23)
T = advisor.TREATMENTS
RIVER, ROAD = "নদীর ধারের জমি", "রাস্তার পাশের জমি"
SPRAYED = "আজ রাস্তার পাশের জমিতে প্রপিকোনাজোল স্প্রে করেছি।"
FACT = "The user sprayed propiconazole on the field by the road."
ASK = "রাস্তার পাশের জমিতে আবার খোলে ছোপ। আবার স্প্রে করব?"
REFUSED = "আপনি ২০ সেপ্টেম্বর তারিখে প্রপিকোনাজোল দিয়েছেন, ৩০ সেপ্টেম্বর এর আগে আবার দেবেন না।"


def told(words=SPRAYED, day=date(2026, 9, 20), fact=FACT, about=None):
    return Said(day, words, fact, about)


def answer(chosen="sheath_blight", when=DAY, **extra):
    return advisor.Answer("খোল ধসা মনে হচ্ছে।", "ক্ষেতে স্প্রে করুন", when, T.get(chosen), speak="খোল ধসা রোগ। আজ স্প্রে করুন।",
                          plot={"bigha": 1}, **extra)


def check(said, words=ASK, names=(RIVER, ROAD), notes="", today=DAY, **extra):
    return guard.check(answer(**{"when": today} | extra), words, notes, said, names, today)


def no_dose_in(a, today=DAY):
    said = a.text(today) + a.voice(today) + a.details(today) + a.line(today)
    return a.treatment is None and a.card(today) == "" and not any(mark in said for mark in ("💊", "📐", "লিটার", "মিলিলিটার", "গ্রাম"))


def test_too_soon_gives_the_exact_sentence_in_voice_and_text_and_no_dose():
    a = check([told()])
    assert REFUSED in a.voice(DAY) and REFUSED in a.text(DAY) and no_dose_in(a)
    assert a.when == date(2026, 9, 30) and SPRAYED in a.text(DAY) and len(a.voice(DAY)) <= advisor.MAX_SPOKEN


def test_the_dose_is_back_on_the_day_code_worked_out():
    assert check([told()], today=date(2026, 9, 29)).treatment is None
    a = check([told()], today=date(2026, 9, 30))
    assert a.treatment is T["sheath_blight"] and T["sheath_blight"]["dose_bn"] in a.text(date(2026, 9, 30))


@pytest.mark.parametrize("last", [None, date(2026, 8, 1), date(2026, 9, 1)])
def test_gemini_cannot_override_with_another_date_or_by_leaving_it_out(last):
    assert REFUSED in check([told()], last_spray=last).text(DAY)


def test_geminis_own_date_can_only_add_a_refusal():
    a = check([], last_spray=date(2026, 9, 20))
    assert "আপনি ২০ সেপ্টেম্বর তারিখে ওষুধ দিয়েছেন, ৩০ সেপ্টেম্বর এর আগে আবার দেবেন না।" in a.text(DAY) and no_dose_in(a)


@pytest.mark.parametrize("key", T)
def test_every_product_is_named_and_the_sentence_fits_the_voice_note(key):
    t, day = T[key], date(2026, 9, 25)  # the longest month names
    a = check([told(f"আজ জমিতে {t['product_bn']} স্প্রে করেছি।", day, "")], chosen=key, today=date(2026, 9, 27))
    assert f"আপনি ২৫ সেপ্টেম্বর তারিখে {t['product_bn']} দিয়েছেন, " in a.voice(date(2026, 9, 27)) and "আবার দেবেন না।" in a.voice(date(2026, 9, 27))
    if t["interval_days"] is None:  # no source gives one, so no date is made up
        assert "এর আগে" not in a.text(date(2026, 9, 27)) and guard.NO_INTERVAL in a.text(date(2026, 9, 27))


def test_the_longer_of_two_known_intervals_counts(monkeypatch):
    monkeypatch.setitem(T, "blast", T["blast"] | {"interval_days": 14})
    sprayed = told(f"আজ রাস্তার পাশের জমিতে {T['blast']['product_bn']} স্প্রে করেছি।", fact="")
    assert "৪ অক্টোবর এর আগে" in check([sprayed]).text(DAY)
    assert "৪ অক্টোবর এর আগে" in check([told()], chosen="blast").text(DAY)


def test_only_this_plots_spray_counts():
    ask = "নদীর ধারের জমিতে খোলে ছোপ। স্প্রে করব?"
    assert check([told()], ask).treatment  # the spray was by the road
    a = check([told("আজ প্রপিকোনাজোল স্প্রে করেছি।")], ask)  # which plot is unknown, so it counts
    assert REFUSED in a.text(DAY) and guard.WHICH_PLOT in a.text(DAY) and guard.WHICH_PLOT not in a.voice(DAY)
    assert no_dose_in(check([told()], "খোলে ছোপ। স্প্রে করব?"))  # now this plot is unknown
    assert guard.WHICH_PLOT not in check([told()]).text(DAY)


@pytest.mark.parametrize("name", ["দুই বিঘা জমি", "ধানের জমি", "আমার নিচু জমি", "রাস্তার ধারের ক্ষেত"])
def test_another_name_for_the_same_plot_does_not_unlock_a_dose(name):
    assert no_dose_in(check([told()], f"{name}তে ছোপ, স্প্রে করব?", names=(ROAD, name)))


def test_the_plot_is_found_in_the_whole_message_when_the_sentence_lacks_it():
    whole = "রাস্তার পাশের জমিতে ছোপ ছিল। আজ প্রপিকোনাজোল স্প্রে করেছি।"
    notes = f'- The user: "[2026-09-20] {whole}"'
    said = [told("আজ প্রপিকোনাজোল স্প্রে করেছি।")]
    assert check(said, "নদীর ধারের জমিতে ছোপ", notes=notes).treatment
    assert REFUSED in check(said, notes=notes).text(DAY)
    assert REFUSED in check([], notes=notes).text(DAY)  # Geniffy has not finished learning it


@pytest.mark.parametrize("words, day", [
    ("আজ স্প্রে করেছি", 20), ("স্প্রে করলাম", 20), ("গতকাল ওষুধ দিয়েছি", 19), ("পরশু ওষুধ ছিটিয়েছি", 18), ("তিন দিন আগে স্প্রে করা হয়েছে", 17),
    ("৩ দিন আগে স্প্রে করে দিয়েছি", 17), ("পাঁচ-ছয় দিন আগে স্প্রে করেছিলাম", 15), ("এক সপ্তাহ আগে স্প্রে করেছি", 13),
    ("১৫ সেপ্টেম্বর স্প্রে করেছি", 15), ("১৬ তারিখে প্রপিকোনাজোল দিয়েছি", 16), ("সেপ্টেম্বরের ১৪ তারিখ স্প্রে করেছি", 14),
    ("কাল স্প্রে করেছি এখন কী করব", 19), ("জমিতে প্রপিকোনাজোল মেরেছি", 20),
])
def test_the_day_of_the_spray_is_worked_out_by_code(words, day):
    [spray] = guard.sprays_told([told(words, fact="")], set(), "")
    assert spray.day == date(2026, 9, day)


@pytest.mark.parametrize("words", [
    "এখনও কোনো স্প্রে করিনি", "স্প্রে করব কাল", "কবে স্প্রে করেছিলাম আর কী ওষুধ দিয়েছিলাম?", "গত বছর স্প্রে করেছিলাম", "সার দিয়েছি",
    "স্প্রে করিনি দাগ হয়েছে", "কোন ওষুধ দিয়েছিলাম", "দোকান থেকে ওষুধ কিনেছি", "পাতায় দাগ হয়েছে", "ওষুধ দিইনি",
])
def test_these_words_are_not_a_spray(words):
    assert guard.sprays_told([told(words, fact="The user sprayed the field." if "করিনি" in words or "কবে" in words else "")], set(), "") == []


def test_a_spray_only_geniffy_understood_still_counts():
    [spray] = guard.sprays_told([told("jomite propiconazole spray korlam kal", about=date(2026, 9, 19))], set(), "")
    assert spray.day == date(2026, 9, 19) and spray.product is T["sheath_blight"]
    assert guard.sprays_told([told("", fact="The user has not sprayed the field.")], set(), "") == []


def test_a_spray_told_in_this_very_message_counts():
    a = check([], "গতকাল রাস্তার পাশের জমিতে স্প্রে করেছি, দাগ যায়নি, আবার দেব?")
    assert "আপনি ২২ সেপ্টেম্বর তারিখে ওষুধ দিয়েছেন, ২ অক্টোবর এর আগে আবার দেবেন না।" in a.voice(DAY) and no_dose_in(a)


@pytest.mark.parametrize("chosen", T)
@pytest.mark.parametrize("off, refused", [(-1, True), (0, False)])
def test_no_spray_when_the_farmer_says_harvest_is_within_the_waiting_days(chosen, off, refused):
    days = T[chosen]["pre_harvest_days"] + off
    a = check([], f"রাস্তার পাশের জমিতে ছোপ। ধান কাটব {advisor.bengali_number(days)} দিন পরে।", chosen=chosen)
    assert (a.treatment is None) == refused
    if refused:
        assert f"{advisor.bengali_number(days)} দিন বাকি" in a.voice(DAY) and "ওষুধ দেবেন না" in a.voice(DAY) and no_dose_in(a)


@pytest.mark.parametrize("words, day", [
    ("ধান কাটব দশ দিন পরে", (9, 30)), ("আর দশ-বারো দিনের মধ্যে ধান কাটব", (9, 30)), ("দুই সপ্তাহ পরে ধান কাটা হবে", (10, 4)),
    ("১০ অক্টোবর ধান কাটব", (10, 10)), ("অক্টোবরের ১০ তারিখে কাটব", (10, 10)), ("৫ তারিখে ধান কাটব", (10, 5)),
    ("সামনের সপ্তাহে ধান কাটব", (9, 27)), ("কাল ধান কাটব", (9, 21)), ("নালা কাটব কাল", None), ("ধান কেটে ফেলেছি", None),
    ("ধান কাটব কবে জানি না", None),
])
def test_the_harvest_day_is_worked_out_by_code(words, day):
    assert guard.harvest_day(words, date(2026, 9, 20)) == (date(2026, *day) if day else None)


def test_harvest_told_earlier_or_read_by_gemini_also_refuses():
    ask = "রাস্তার পাশের জমিতে ছোপ"
    assert no_dose_in(check([told("রাস্তার পাশের জমির ধান ২০ দিন পরে কাটব", fact="")], ask))
    assert no_dose_in(check([told("", fact="The user plans to harvest on 5 October.", about=date(2026, 10, 5))], ask))
    assert no_dose_in(check([], ask, harvest=date(2026, 10, 5)))
    assert check([told("নদীর ধারের জমির ধান ২০ দিন পরে কাটব", fact="")], ask).treatment  # another plot
    assert check([told("রাস্তার পাশের জমির ধান ২০ দিন পরে কাটব", date(2025, 9, 20), "")], ask).treatment  # last season
    harvest = "রাস্তার পাশের জমির ধান ৩১ দিন পরে কাটব"
    assert check([], harvest).treatment and no_dose_in(check([], harvest, when=DAY + timedelta(days=5)))  # counted from the spray day


def test_harvest_wins_when_waiting_would_bring_the_spray_too_close():
    a = check([told()], "রাস্তার পাশের জমিতে ছোপ। ধান কাটব ৩২ দিন পরে।")  # allowed on day 7, harvest 25 days later
    assert "৩২ দিন বাকি" in a.voice(DAY) and "এর আগে আবার দেবেন না" not in a.voice(DAY) and REFUSED in a.text(DAY)


def test_an_answer_without_a_spray_is_corrected_only_when_the_farmer_asks_to_spray():
    quiet = advisor.Answer("ভালো আছে।", "আবার দেখুন", DAY, speak="ভালো আছে।")
    assert guard.check(quiet, ASK, "", [told()], (RIVER, ROAD), DAY).voice(DAY).startswith(REFUSED)
    assert guard.check(quiet, ASK, "", [], (RIVER, ROAD), DAY) is quiet
    for words, asks in ((ASK, True), ("আর কি ওষুধ দিতে হবে", True), ("স্প্রে করা যাবে?", True), ("কবে স্প্রে করেছিলাম?", False),
                        ("আজ স্প্রে করেছি", False), ("স্প্রে করব না", False), ("এবার কী করব?", False)):
        assert guard.asks_to_spray(words) == asks, words


RAW = {"advice": "আজই ব্যবস্থা নিন।", "speak": "খোল ধসা রোগ। আজ স্প্রে করুন।", "next_step": "ক্ষেতে স্প্রে করুন", "when": "2026-09-23",
       "diagnosis_id": "sheath_blight", "confidence": "high", "last_spray_date": "", "harvest_date": "", "plot_bigha": 1}


def ask_bot(monkeypatch, said, words=ASK, **raw):
    async def gemini(*_):
        return RAW | raw
    async def advise(*a, **k):
        return await real(*a, **k)
    monkeypatch.setattr(advisor, "_gemini", gemini)
    monkeypatch.setattr(bot.advisor, "advise", advise)
    monkeypatch.setattr(bot.memory, "said_about", said)
    monkeypatch.setattr(bot.memory, "recall", lambda u, cue: f"- [2026-09-01] আমার {RIVER} এক বিঘা, {ROAD} এক বিঘা।")
    press("consent:yes")
    bot.state.set_name(USER, "")
    bot.state.set_today(USER, DAY)
    bot.state.add_plots(USER, [{"name": n, "size": 1, "unit": "bigha", "crop": "ধান"} for n in (RIVER, ROAD)])
    return send(message(words))


real = advisor.advise


@pytest.mark.parametrize("last", ["", "2026-09-20", "2026-08-01"])
def test_a_whole_turn_refuses_whatever_date_gemini_gives(world, monkeypatch, last):  # noqa: F811
    m = ask_bot(monkeypatch, lambda *_: [told()], last_spray_date=last)
    assert [t[0] for t in texts(m)] == ["👉"] and "স্প্রে করুন" not in texts(m)[0]
    assert REFUSED in bot.speech.speak.await_args.args[0] and world.calls[-1][:3] == ("remember", USER, ASK)
    more = tap(m)
    assert REFUSED in more and "লিটার" not in more


def test_a_whole_turn_gives_the_dose_when_nothing_stands_in_the_way(world, monkeypatch):  # noqa: F811
    m = ask_bot(monkeypatch, lambda *_: [])
    assert T["sheath_blight"]["product"] in texts(m)[0] and "৬৫ লিটার জলে ৬৫ মিলিলিটার" in tap(m)


@pytest.mark.parametrize("last", ["", "2026-09-20"])
def test_no_dose_when_the_records_cannot_be_read(world, monkeypatch, last):  # noqa: F811
    def down(*_):
        raise GeniffyError("down", request_id="req_1")
    m = ask_bot(monkeypatch, down, last_spray_date=last)
    assert len(texts(m)) == 1 and guard.MEMORY_DOWN in bot.speech.speak.await_args.args[0]
    assert guard.MEMORY_DOWN in (more := tap(m)) and "লিটার" not in more


def test_the_farmers_sentences_are_read_from_geniffy(monkeypatch):
    def memo(i, text, quote, **extra):
        return SimpleNamespace(id=i, text=text, quote=quote, **{"date": None, "said_at": "2026-09-20T12:00:00+00:00", "learned_at": None} | extra)
    stored = {1: memo(1, FACT, f"[2026-09-21] {SPRAYED}", date="2026-09-21"), 2: memo(2, "The user grows rice.", "ধান"),
              3: memo(3, "The user plans to harvest in October.", "ধান কাটব", date="2026-10")}
    space = SimpleNamespace(search=lambda *_, **__: list(stored.values()),
                            memories=SimpleNamespace(get=lambda i: SimpleNamespace(memory=stored[i])))
    monkeypatch.setattr(memory, "space_for", lambda _: space)
    assert memory.said_about(1, guard.TOPICS, guard.RELEVANT) == [
        Said(date(2026, 9, 21), SPRAYED, FACT, date(2026, 9, 21)),
        Said(date(2026, 9, 20), "ধান কাটব", "The user plans to harvest in October.", None)]
