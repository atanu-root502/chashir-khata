"""Offline: a storm warning. Code picks the steps and the order of plots; Gemini only points at memory and rewords."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest

from src.app import bot
from src.server import advisor, storm, village
from geniffy import GeniffyError
from src.memory.memory import Said
from test_bot import USER, message, press, send, texts, world, fresh_locks, tap  # noqa: F401

DAY = date(2026, 9, 20)
NEWS = "ঝড়ের খবর শুনেছি"
RIVER, ROAD = "নদীর ধারের জমি", "রাস্তার পাশের জমি"
FLOOD = "Riverside land was flooded by cyclone Aila last year (2025)."
WORDS = "গত বছর আইলায় নদীর ধারের জমি ডুবে গিয়েছিল"
NOTES = f"""What is known (facts):
- [2026-09-10] The user has 1 bigha of land beside the road.
- [2026-09-10] The user has 2 bigha of land on the riverbank.
- [2026-09-10] {FLOOD}"""
ROAD_PLOT = {"name": ROAD, "line": "The user has 1 bigha of land beside the road.", "risk_line": "", "harvest_date": ""}
RIVER_PLOT = {"name": RIVER, "line": "The user has 2 bigha of land on the riverbank.", "risk_line": FLOOD, "harvest_date": ""}
WORDING = {"drain": "নদীর ধারের জমিতে আগে জল ঢুকেছিল, তাই ওখানকার নালা আগে পরিষ্কার করুন।",
           "harvest": "ধান আশি ভাগ পেকে গেলে ঝড়ের আগেই কেটে ঢেকে রাখুন।",
           "delay": "ঝড় থামার পর ৪৮ ঘণ্টা স্প্রে আর সার বন্ধ রাখুন।",
           "storage": "বীজ আর সার উঁচু শুকনো জায়গায় রাখুন।"}
RAW = {"storm": "coming", "plots": [ROAD_PLOT, RIVER_PLOT], "steps": WORDING}


def prepare(monkeypatch, raw, words=NEWS, notes=NOTES, **extra):
    ask = AsyncMock(**({"side_effect": raw} if isinstance(raw, (Exception, type)) else {"return_value": raw}))
    monkeypatch.setattr(advisor, "_gemini", ask)
    return asyncio.run(storm.prepare(notes, words, DAY, **extra))


@pytest.mark.parametrize("words", ["ঝড়ের খবর শুনেছি", "সাইক্লোন আসছে", "ঘূর্ণিঝড় হবে নাকি", "নিম্নচাপ হয়েছে", "ভারী বৃষ্টি হবে",
                                   "ঝ\u09dc আসছে", "ঝ\u09a1\u09bc আসছে"])  # ড় typed both ways
def test_storm_words_are_noticed(words):
    assert storm.mentioned(words)


@pytest.mark.parametrize("words", ["পাতায় দাগ", "আজ বৃষ্টি হয়েছে", WORDS, ""])
def test_other_words_are_not_a_storm_warning(words):
    assert not storm.mentioned(words)


def test_the_plot_that_flooded_before_comes_first_in_voice_and_text(monkeypatch):
    answer = prepare(monkeypatch, RAW)  # Gemini listed the road plot first
    answer.flooded.words = WORDS
    voice, text = answer.voice(DAY), answer.text(DAY)
    assert voice.startswith(f"আজই করুন, {RIVER}") and "৪৮ ঘণ্টা" in voice and ROAD not in voice and len(voice) <= advisor.MAX_SPOKEN
    assert 0 < text.index(RIVER) < text.index(ROAD)
    assert f"📒 আপনার খাতায়, ১০ সেপ্টেম্বর: “{WORDS}”" in text
    assert f"১. {WORDING['drain']} তারপর একই কাজ: {ROAD}।" in text
    assert text.index("১.") < text.index("২.") < text.index("৩.") < text.index("৪.")
    assert storm.NO_FORECAST in text and f"👉 পরের কাজ: আজ, ২০ সেপ্টেম্বর, {RIVER}:" in text


@pytest.mark.parametrize("step, said", [
    ("drain", "রাস্তার পাশের জমির নালা আগে পরিষ্কার করুন।"),  # the wrong plot first
    ("drain", "নালা পরিষ্কার করুন।"), ("drain", "Clear the drains."), ("drain", "নদীর ধারের জমির নালায় ২ কেজি চুন দিন।"),
    ("drain", "নদীর ধারের জমির নালা ৩ দিন পরে পরিষ্কার করুন।"), ("drain", "নদীর ধারের জমির নালায় দুই কেজি চুন দিন।"),
    ("drain", "নদীর ধারের জমির নালা পরিষ্কার করুন, তারপর স্প্রে করুন।"), ("drain", "নদীর ধারের জমির নালা, " + "খুব " * 50),
    ("delay", "ঝড় থামার ২৪ ঘণ্টা পর পর্যন্ত স্প্রে বা সার দেবেন না।"), ("delay", "ঝড় থামার ৪৮ ঘণ্টা পর স্প্রে আর সার দিন।"),
    ("delay", "ঝড় থামার ৪৮ ঘণ্টা পর পর্যন্ত স্প্রে দেবেন না।"), ("delay", "ঝড়ের ৪৮ ঘণ্টা আগে স্প্রে বা সার দেবেন না।"),
    ("harvest", "ধান এখনই কেটে ফেলুন।"), ("storage", "বীজ ঘরে রাখুন।"), ("storage", ""),
])
def test_wording_that_loses_the_meaning_is_replaced_by_the_playbook(monkeypatch, step, said):
    text = prepare(monkeypatch, RAW | {"steps": WORDING | {step: said}}).text(DAY)
    assert storm.STEPS[step]["do_bn"] in text and (not said or said not in text)
    assert text.index(RIVER) < text.index(ROAD)


@pytest.mark.parametrize("name", [RIVER, "ক" * 31 + " জমি"])
@pytest.mark.parametrize("extra", ["", "গত বছর এখানে অনেক দিন ধরে জল দাঁড়িয়ে ছিল বলে "])
def test_the_48_hour_warning_is_always_heard(monkeypatch, name, extra):
    raw = RAW | {"plots": [RIVER_PLOT | {"name": name}], "steps": {"drain": f"{name}: {extra}নালা পরিষ্কার করুন।"}}
    voice = prepare(monkeypatch, raw).voice(DAY)
    assert name in voice and storm.STEPS["delay"]["say_bn"] in voice and len(voice) <= advisor.MAX_SPOKEN


def test_harvest_names_a_plot_only_when_it_is_nearly_due(monkeypatch):
    def text(road, river):
        plots = [ROAD_PLOT | {"harvest_date": road}, RIVER_PLOT | {"harvest_date": river}]
        return prepare(monkeypatch, RAW | {"plots": plots, "steps": {}}).text(DAY)
    cut = storm.STEPS["harvest"]["do_bn"]
    assert f"আগে {ROAD}: {cut}" in text("2026-09-28", "2026-10-30")
    assert cut not in text("2026-10-25", "2026-10-30")  # neither is near
    assert f"২. {cut}" in text("", "2026-10-30")  # one is unknown: said as a condition, without a plot
    assert f"২. {cut}" in text("2025-11-01", "not a date")


@pytest.mark.parametrize("change", [{"line": "The user has a plot by the pond."}, {"line": ""}, {"name": "pond"},
                                    {"name": "প্রপিকোনাজোল জমি"}])
def test_a_plot_that_is_not_in_memory_is_dropped(monkeypatch, change):
    answer = prepare(monkeypatch, RAW | {"plots": [RIVER_PLOT | change, ROAD_PLOT]})
    assert answer.voice(DAY).startswith(f"আজই আগে {ROAD}") and answer.flooded is None


def test_plots_gemini_left_out_are_added_and_a_flooded_one_still_goes_first(monkeypatch):
    answer = prepare(monkeypatch, RAW | {"plots": [RIVER_PLOT]}, plot_names=(ROAD, RIVER, "দুই বিঘা জমি"))
    assert f"তারপর একই কাজ: {ROAD}।" in answer.text(DAY)  # once, and nothing for a name that says nothing
    notes = f'{NOTES}\n- The user: "[2026-09-10] {WORDS}"'
    answer = prepare(monkeypatch, RAW | {"plots": [ROAD_PLOT]}, notes=notes, plot_names=(ROAD, RIVER))
    assert answer.voice(DAY).startswith((f"আজই আগে {RIVER}", f"আজই করুন, {RIVER}"))
    assert answer.flooded.words == WORDS
    assert ROAD not in prepare(monkeypatch, RAW, memory_ok=False, plot_names=(ROAD, RIVER)).text(DAY)


@pytest.mark.parametrize("risk", ["The user has 2 bigha of land on the riverbank.", "The riverbank sank in 2019.", ""])
def test_a_flood_must_be_in_memory(monkeypatch, risk):
    answer = prepare(monkeypatch, RAW | {"plots": [ROAD_PLOT, RIVER_PLOT | {"risk_line": risk}]})
    assert answer.flooded is None and answer.voice(DAY).startswith(f"আজই আগে {ROAD}")


def test_a_low_plot_named_only_now_counts(monkeypatch):
    words = f"সাইক্লোন আসছে, আমার {RIVER} খুব নিচু"
    raw = RAW | {"plots": [RIVER_PLOT | {"line": words, "risk_line": words}]}
    assert prepare(monkeypatch, raw, words, "Nothing is known.").voice(DAY).startswith(f"আজই করুন, {RIVER}")
    raw["plots"].append(ROAD_PLOT)  # memory was not read, so this one has nothing behind it
    answer = prepare(monkeypatch, raw, words, NOTES, memory_ok=False)
    assert answer.advice.endswith(storm.NO_MEMORY) and RIVER in answer.text(DAY) and ROAD not in answer.text(DAY)


def test_unusable_replies_still_give_the_playbook_but_no_invented_plot(monkeypatch):
    answer = prepare(monkeypatch, {"storm": "maybe"})
    assert answer.voice(DAY).startswith(f"আজই করুন, {storm.STEPS['drain']['do_bn']}") and answer.next_step.startswith("নিচু জমি")
    for broken in ({"storm": "coming"}, {"storm": "coming", "plots": ["x", {}], "steps": "x"}):
        assert all(s["do_bn"] in prepare(monkeypatch, broken).text(DAY) for s in storm.BOOK["steps"])
    with pytest.raises(advisor.GeminiOffline):
        prepare(monkeypatch, advisor.GeminiOffline("timeout"))


@pytest.mark.parametrize("kind", ["past", "none"])
def test_a_storm_that_is_over_gets_the_usual_advice(monkeypatch, kind):
    assert prepare(monkeypatch, RAW | {"storm": kind}) is None


def test_the_playbook_itself_passes_its_own_rules():
    assert list(storm.STEPS) == ["drain", "harvest", "delay", "storage"]
    for step in storm.BOOK["steps"]:
        where = [storm.Plot(RIVER)] if step["names_plots"] else []
        said = f"{RIVER}: {step['do_bn']}" if where else step["do_bn"]
        assert storm._worded(step, said, where, where) == said
        assert bool(step["source_url"]) == bool(step["source_quote"])


def test_a_whole_storm_turn(world, monkeypatch):  # noqa: F811
    """Recall asks for past damage, the plan is sent, and only the farmer's words are saved."""
    press("consent:yes")
    prepare(monkeypatch, RAW)  # leaves the fake Gemini in place
    monkeypatch.setattr(bot.memory, "recall", lambda u, cue: world.calls.append(("recall", cue)) or NOTES)
    monkeypatch.setattr(bot.memory, "farmer_words", lambda u, fact: WORDS if fact == FLOOD else None)
    bot.state.set_today(USER, DAY)
    m = send(message(NEWS))
    assert "flood" in world.calls[0][1] and NEWS in world.calls[0][1]
    assert texts(m) == [f"👉 {RIVER}: {storm.STEPS['drain']['do_bn'].rstrip('।')} — আজ, ২০ সেপ্টেম্বর"]
    assert world.calls[-1] == ("remember", USER, NEWS, DAY)
    bot.advisor.advise.assert_not_awaited()
    said = tap(m)
    assert WORDS in said and storm.NO_FORECAST in said and all(s["do_bn"] in said for s in storm.BOOK["steps"]) and len(said) <= 350


@pytest.mark.parametrize("report", ["নদীর ধারের জমিতে জল ঢুকেছিল", WORDS, "গত মাসে ঝড়ে নদীর ধারের জমির ক্ষতি হয়েছে"])
def test_the_farmers_storm_reports_are_saved_word_for_word(world, monkeypatch, report):  # noqa: F811
    press("consent:yes")
    prepare(monkeypatch, RAW | {"storm": "past"})
    send(message(report))
    bot.advisor.advise.assert_awaited_once()
    assert world.calls[-1][:3] == ("remember", USER, report)


# ---- Two plots, one that went under water: it always leads, whatever Gemini says ----

AILA = Said(date(2026, 9, 10), WORDS, FLOOD)
FIRST = f"👉 {RIVER}: {storm.STEPS['drain']['do_bn'].rstrip('।')} — আজ, ২০ সেপ্টেম্বর"
ROAD_FIRST = WORDING | {"drain": "রাস্তার পাশের জমির নালা আগে পরিষ্কার করুন।"}


def storm_turn(monkeypatch, raw, said=lambda *_: [AILA], notes=NOTES):
    """A whole bot turn for a farmer with two plots, the road plot first in their profile. Returns voice 1 and the message."""
    press("consent:yes")
    monkeypatch.setattr(advisor, "_gemini", AsyncMock(return_value=raw))
    monkeypatch.setattr(bot.memory, "recall", lambda *_: notes)
    monkeypatch.setattr(bot.memory, "said_about", said)
    monkeypatch.setattr(bot.memory, "farmer_words", lambda *_: None)
    bot.state.set_today(USER, DAY)
    bot.state.add_plots(USER, [{"name": n, "size": 1, "unit": "bigha", "crop": "ধান"} for n in (ROAD, RIVER)])
    m = send(message(NEWS))
    return bot.speech.speak.await_args.args[0], m


@pytest.mark.parametrize("raw", [
    RAW | {"steps": ROAD_FIRST},
    RAW | {"plots": [ROAD_PLOT, RIVER_PLOT | {"risk_line": ""}], "steps": ROAD_FIRST},
    RAW | {"plots": [ROAD_PLOT, RIVER_PLOT | {"risk_line": "Riverside land sank."}]},
    RAW | {"plots": [ROAD_PLOT | {"risk_line": FLOOD}, RIVER_PLOT], "steps": ROAD_FIRST},
    RAW | {"plots": [ROAD_PLOT | {"risk_line": FLOOD}, RIVER_PLOT | {"risk_line": ""}]},
    RAW | {"plots": [ROAD_PLOT]}, RAW | {"plots": []}, {"storm": "maybe"},
], ids=["wording", "no flood", "flood reworded", "flood on both", "flood on the wrong plot", "plot left out", "no plots", "unusable"])
def test_the_flooded_plot_leads_voice_and_next_step_however_gemini_errs(world, monkeypatch, raw):  # noqa: F811
    voice, m = storm_turn(monkeypatch, raw)
    assert texts(m) == [FIRST]
    assert RIVER in voice and "রাস্তা" not in voice and storm.STEPS["delay"]["say_bn"] in voice and len(voice) <= advisor.MAX_SPOKEN
    more = tap(m)
    assert RIVER in more.partition(ROAD)[0] and f"“{WORDS}”" in more  # the road plot is left out when there is no room


def test_the_flooded_plot_leads_when_only_the_recalled_notes_can_be_read(world, monkeypatch):  # noqa: F811
    def down(*_):
        raise GeniffyError("down")
    voice, m = storm_turn(monkeypatch, {"storm": "coming", "plots": [ROAD_PLOT]}, down, f'{NOTES}\n- The user: "[2026-09-10] {WORDS}"')
    assert texts(m) == [FIRST] and RIVER in voice


@pytest.mark.parametrize("words", ["নদীর ধারের জমিটা খুব নিচু", "বর্ষায় নদীর ধারের দুই বিঘা জমিতে জল জমে"])
@pytest.mark.parametrize("road", ["রাস্তার পাশের জমিতে পোকায় ধান নষ্ট হয়েছে", "রাস্তার পাশের জমিতে কখনও জল জমে না"])
def test_low_ground_comes_before_other_damage_and_before_a_flood_that_never_was(monkeypatch, words, road):
    said = [Said(DAY, road, "Water stood on the roadside land or it was damaged."), Said(date(2026, 9, 10), words, "Low land.")]
    answer = prepare(monkeypatch, RAW | {"plots": [ROAD_PLOT, RIVER_PLOT | {"risk_line": ""}]}, said=said)
    assert answer.line(DAY).startswith(f"👉 {RIVER}:") and RIVER in answer.voice(DAY) and ROAD not in answer.voice(DAY)
    assert answer.flooded.words == words


def test_geminis_flood_line_must_not_deny_the_flood(monkeypatch):
    dry = "The roadside land did not flood."
    raw = RAW | {"plots": [ROAD_PLOT | {"risk_line": dry}, RIVER_PLOT]}
    assert prepare(monkeypatch, raw, notes=f"{NOTES}\n- [2026-09-10] {dry}").line(DAY).startswith(f"👉 {RIVER}:")


def test_another_plot_is_not_slipped_in_by_half_its_name(monkeypatch):
    drain = "রাস্তার জমি আর নদীর ধারের জমির নালা পরিষ্কার করুন।"
    assert "রাস্তার" not in prepare(monkeypatch, RAW | {"steps": {"drain": drain}}).voice(DAY)


def test_a_villages_storm_alert_also_starts_with_the_flooded_plot():
    plots = [storm.Plot(ROAD, storm.worst([Said(DAY, "রাস্তার পাশের জমিতে পোকায় ধান নষ্ট হয়েছে")])), storm.Plot(RIVER, storm.worst([AILA]))]
    answer = village.storm_alert(village.View(1, "ক", plots), "গ্রাম", "ঝড় আসছে", DAY)
    assert answer.line(DAY) == FIRST and RIVER in answer.voice(DAY) and ROAD not in answer.voice(DAY)


def test_a_flood_the_farmer_placed_on_one_plot_is_taken_off_the_other():
    raw = {"plots": [ROAD_PLOT | {"risk_line": FLOOD}, RIVER_PLOT]}
    assert {p.name: p.risk and p.risk.words for p in storm.plots(raw, NOTES, DAY, (), [AILA])} == {RIVER: WORDS, ROAD: None}


def test_the_farmers_own_sentence_beats_a_flood_only_gemini_placed():
    other = "The land was submerged by cyclone Aila."  # the same flood as Geniffy worded it elsewhere
    raw = {"plots": [ROAD_PLOT | {"risk_line": other}, RIVER_PLOT]}
    answer = storm.plan(storm.plots(raw, f"{NOTES}\n- [2026-09-10] {other}", DAY, (), [AILA]), None, DAY)
    assert answer.line(DAY) == FIRST


def test_an_old_flood_still_counts_after_newer_damage_of_another_kind():
    pests = [Said(DAY, f"{plot}তে পোকায় ধান নষ্ট হয়েছে") for plot in (ROAD, RIVER)]
    answer = storm.plan(storm.plots({"plots": [ROAD_PLOT, RIVER_PLOT]}, NOTES, DAY, (), [*pests, AILA]), None, DAY)
    assert answer.line(DAY) == FIRST and answer.flooded.words == WORDS
