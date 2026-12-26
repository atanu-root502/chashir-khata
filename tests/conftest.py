import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotenv import load_dotenv

load_dotenv(Path(__file__).parents[1] / ".env")


@pytest.fixture(autouse=True)
def own_database(monkeypatch, tmp_path):
    """No test ever touches the bot's real state.sqlite3."""
    from src.server import state
    monkeypatch.setattr(state, "PATH", tmp_path / "test.sqlite3")


@pytest.fixture
def farmer():
    """A synthetic farmer whose space is always erased afterwards."""
    if not os.environ.get("GENIFFY_API_KEY"):
        pytest.skip("GENIFFY_API_KEY is not set")
    from src.memory import memory
    user = f"test_{uuid.uuid4().hex[:12]}"
    yield user
    memory.forget(user)


@pytest.fixture(autouse=True)
def nothing_pending():
    """No test inherits another's dose that waits for a plot size, and out-of-list problems are counted apart."""
    from src.app import bot
    bot.to_size.clear()
    yield
    bot.to_size.clear()


@pytest.fixture(autouse=True)
def unknown_log(monkeypatch, tmp_path):
    """Out-of-list problems are counted in a file of each test's own, never the bot's unknown_problems.log."""
    from src.server import advisor
    monkeypatch.setattr(advisor, "UNKNOWN_LOG", tmp_path / "unknown_problems.log")
    return tmp_path / "unknown_problems.log"


@pytest.fixture(autouse=True)
def no_weather(monkeypatch, request):
    """Offline tests never reach Open-Meteo: the network is down unless a test fakes a forecast. Live tests may."""
    from src.server import weather
    weather.clear()
    for name in ("WEATHER_DEMO", "WEATHER_GUST_KMH"):
        monkeypatch.delenv(name, raising=False)
    if "live" not in request.keywords:
        async def offline(params):
            raise OSError("no network in offline tests")
        monkeypatch.setattr(weather, "_get", offline)
    yield
    weather.clear()


@pytest.fixture
def notebook(monkeypatch):
    """This project's memory.py interface, faked in the process for offline tests that need memory to keep words.

    One list per farmer of what remember() was given, in their own words and dated by the demo clock, the way the
    bot sends them to Geniffy. Nothing reaches Geniffy: its client refuses. calls lists every read and write.
    """
    from src.memory import memory
    spaces, calls = {}, []

    def no_geniffy(*_, **__):
        raise AssertionError("an offline test reached Geniffy")
    monkeypatch.setattr(memory, "_client", no_geniffy)

    def lines(user):
        kept = spaces.get(user, [])
        return "\n".join(f"- [{s.day.isoformat()}] {s.words}" for s in kept) if kept else memory.NOTHING_KNOWN

    def closest(user, fact):
        kept = spaces.get(user, [])
        best = max(kept, key=lambda s: memory._similarity(fact, s.words), default=None)
        return best if best and memory._similarity(fact, best.words) >= 0.6 else None

    def remember(user, words, day):
        calls.append(("remember", user, words, day))
        spaces.setdefault(user, []).append(memory.Said(day, words, source=f"s{len(calls)}"))

    def correct(user, old_fact, words, day):
        calls.append(("correct", user, old_fact, words, day))
        if not (old := closest(user, old_fact)):
            return False
        kept = spaces[user]
        kept[kept.index(old)] = memory.Said(day, words, source=f"s{len(calls)}")
        return True

    def correct_name(user, old, new, day):
        calls.append(("correct_name", user, old, new, day))
        kept = spaces.get(user, [])
        found = [i for i, s in enumerate(kept) if memory.name_fact(old) in s.words]
        for i in found:
            kept[i] = memory.Said(day, memory.name_fact(new), source=kept[i].source)
        return bool(found)

    def farmer_words(user, fact):
        calls.append(("farmer_words", user, fact))
        best = closest(user, fact)
        return best.words if best else None

    def said_about(user, topics, relevant):
        calls.append(("said_about", user))
        return list(spaces.get(user, []))

    def everything_said(user):
        calls.append(("everything_said", user))
        return list(spaces.get(user, []))

    def recall(user, cue):
        calls.append(("recall", user, cue))
        return lines(user)

    def context(user, question=memory.OVERVIEW):
        calls.append(("context", user))
        return lines(user)

    def forget(user):
        calls.append(("forget", user))
        spaces.pop(user, None)

    for name, fake in (("remember", remember), ("correct", correct), ("correct_name", correct_name),
                       ("farmer_words", farmer_words), ("said_about", said_about), ("everything_said", everything_said),
                       ("recall", recall), ("context", context), ("forget", forget)):
        monkeypatch.setattr(memory, name, fake)
    return SimpleNamespace(spaces=spaces, calls=calls)


def needs(*keys: str):
    """Skip a live test when a key is missing from .env."""
    missing = [k for k in keys if not os.environ.get(k)]
    return pytest.mark.skipif(bool(missing), reason=f"{', '.join(missing)} not set")
