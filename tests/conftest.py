import os
import uuid
from pathlib import Path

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
