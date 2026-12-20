"""Offline: the SQLite profile, /profile, and /forget erasing both the profile and the Geniffy space."""
import asyncio
import sqlite3
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from geniffy import GeniffyError

from src.app import bot
from src.server import advisor, state

USER, DAY = 7, date(2026, 12, 1)
RIVER = {"name": "নদীর ধারের জমি", "size": 2.0, "unit": "bigha", "crop": "ধান"}
GAP = {"name": "", "size": None, "unit": None, "crop": ""}


@pytest.fixture(autouse=True)
def db(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "PATH", tmp_path / "state.sqlite3")
    monkeypatch.setattr(bot, "RETRY_WAIT", 0)
    bot.turn.clear()
    return state.PATH


def run(handler, text="/x"):
    m = SimpleNamespace(text=text, voice=None, reply_text=AsyncMock(), reply_voice=AsyncMock(),
                        date=datetime.now(timezone.utc), chat=SimpleNamespace(send_action=AsyncMock()))
    asyncio.run(handler(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m.reply_text.await_args.args[0]


def press(data):
    query = SimpleNamespace(data=data, message=None, answer=AsyncMock(), edit_message_text=AsyncMock())
    asyncio.run(bot.pressed(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER)), None))
    return query.edit_message_text.await_args.args[0]


def test_a_new_row_has_every_field():
    state.set_consent(USER, True)
    row = state.profile(USER)
    assert set(row) == {"telegram_id", "name", "created_at", "last_seen", "consent", "demo_date", "plots", *state.ADDED}
    assert (row["telegram_id"], row["name"], row["consent"], row["demo_date"], row["plots"]) == (USER, None, 1, None, [])
    assert row["created_at"] == row["last_seen"]


def test_the_first_version_of_the_table_is_carried_over(db):
    with sqlite3.connect(db) as old:
        old.execute("CREATE TABLE farmers (id INTEGER PRIMARY KEY, consent INTEGER DEFAULT 0, day TEXT)")
        old.execute("INSERT INTO farmers VALUES (?, 1, '2026-12-01'), (8, 0, NULL)", (USER,))
    assert state.has_consent(USER) and state.today(USER) == DAY and not state.has_consent(8)
    assert state.profile(USER)["plots"] == []


def test_last_seen_moves_but_touch_never_creates_a_row(monkeypatch):
    state.touch(USER)
    assert state.profile(USER) is None
    state.set_consent(USER, True)
    monkeypatch.setattr(state, "_now", lambda: "2030-01-01T00:00:00+00:00")
    state.touch(USER)
    row = state.profile(USER)
    assert row["last_seen"].startswith("2030") and not row["created_at"].startswith("2030")


def test_plots_are_merged_by_name():
    state.add_plots(USER, [RIVER])
    state.add_plots(USER, [GAP | {"name": RIVER["name"], "crop": "আলু"}])  # a new crop keeps the known size
    assert state.profile(USER)["plots"] == [RIVER | {"crop": "আলু"}]
    state.add_plots(USER, [GAP | {"size": 3.0, "unit": "bigha"}])  # no name, but there is only one plot
    assert state.profile(USER)["plots"][0]["size"] == 3
    state.add_plots(USER, [GAP | {"name": "উঁচু জমি", "crop": "পাট"}])
    state.add_plots(USER, [GAP | {"crop": "সরষে"}])  # unclear which of two plots: ignored
    assert [p["crop"] for p in state.profile(USER)["plots"]] == ["আলু", "পাট"]


def test_an_unnamed_plot_gets_its_name_later():
    state.add_plots(USER, [GAP | {"crop": "ধান"}])
    state.add_plots(USER, [RIVER])
    assert state.profile(USER)["plots"] == [RIVER]


def test_gemini_plots_are_cleaned_and_never_spoil_the_advice():
    heard = [{"name": "নদীর ধারের জমি", "acre": 0, "bigha": 2, "katha": 5, "crop": "ধান"},
             {"name": "", "acre": 0, "bigha": 0, "katha": 0, "crop": ""}, "junk", None,
             {"name": "বড় জমি", "acre": 9999, "bigha": 0, "katha": 0, "crop": "ধান"},
             {"name": "ক" * 41, "acre": 1, "bigha": 0, "katha": 0, "crop": ""}]
    assert advisor._plots_heard({"plots_heard": heard}) == [RIVER | {"size": 45.0, "unit": "katha"}]
    assert advisor._plots_heard({}) == []


def test_profile_is_shown_in_bengali_and_needs_consent():
    assert run(bot.show_profile) == bot.ASK_CONSENT
    state.set_consent(USER, True)
    assert "জমি: এখনও জানি না" in run(bot.show_profile)
    state.add_plots(USER, [RIVER])
    assert "🌾 নদীর ধারের জমি: ২ বিঘা, ধান" in run(bot.show_profile)


def test_a_turn_fills_the_profile_only_after_geniffy_has_the_words(monkeypatch):
    state.set_consent(USER, True)
    state.set_name(USER, "")
    answer = advisor.Answer("ক্ষেত দেখুন।", "আবার দেখুন", DAY, plots_heard=[RIVER])
    monkeypatch.setattr(bot.memory, "recall", lambda *_: "notes")
    monkeypatch.setattr(bot.advisor, "advise", AsyncMock(return_value=answer))
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(return_value=b"OggS"))

    def down(*_):
        raise GeniffyError("down", request_id="req_1")
    monkeypatch.setattr(bot.memory, "remember", down)
    run(bot.heard, "দুই বিঘা ধান")
    assert state.profile(USER)["plots"] == []
    monkeypatch.setattr(bot.memory, "remember", lambda *_: None)
    run(bot.heard, "দুই বিঘা ধান")
    assert state.profile(USER)["plots"] == [RIVER]


def test_forget_erases_the_row_and_the_space(monkeypatch, db):
    forgotten = []
    monkeypatch.setattr(bot.memory, "forget", forgotten.append)
    state.set_consent(USER, True)
    state.set_today(USER, DAY)
    state.add_plots(USER, [RIVER])
    assert press("forget:yes") == bot.FORGOTTEN
    assert forgotten == [USER] and state.profile(USER) is None
    assert RIVER["name"].encode() not in db.read_bytes()  # overwritten on disk too


def test_forget_keeps_the_row_when_geniffy_fails_so_it_can_be_tried_again(monkeypatch):
    def down(_):
        raise GeniffyError("down", request_id="req_1")
    monkeypatch.setattr(bot.memory, "forget", down)
    state.set_consent(USER, True)
    assert press("forget:yes") == bot.TRY_LATER and state.profile(USER)
