"""Offline: Open-Meteo is faked. Rain before a spray, storm alerts from forecast gusts, and no reply ever broken by it."""
import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.app import bot
from src.memory import memory
from src.server import advisor, guardrails, speech, state, storm, weather
from test_advice import DAY, RAW, ROW_3, T, USER, details, farm, say, spoken, written  # noqa: F401
from test_bot import fresh_locks  # noqa: F401

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy


def now() -> datetime:
    return datetime.now(state.INDIA)


def hourly(rain_in: int | None = None, gust: float = 20, gust_in: int = 5, chance: int = 0) -> dict:
    """Open-Meteo's answer: two hours already past, then 46 ahead. rain_in and gust_in count hours from now."""
    start = now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    hours = [start + timedelta(hours=i) for i in range(48)]
    ahead = [(h - now().replace(minute=0, second=0, microsecond=0)) // timedelta(hours=1) for h in hours]
    return {"hourly": {"time": [h.strftime("%Y-%m-%dT%H:%M") for h in hours],
                       "precipitation": [2.0 if a == rain_in or a < 0 else 0.0 for a in ahead],
                       "precipitation_probability": [chance for _ in ahead],
                       "wind_gusts_10m": [gust if a == gust_in else 15.0 for a in ahead]}}


@pytest.fixture
def sky(monkeypatch):
    """The forecast the fake Open-Meteo gives, and every request made to it."""
    w = SimpleNamespace(answer=hourly(), asked=[])

    async def get(params):
        w.asked.append(params)
        if isinstance(w.answer, Exception):
            raise w.answer
        return w.answer
    monkeypatch.setattr(weather, "_get", get)
    return w


def fc(answer: dict) -> weather.Forecast:
    return weather._read(weather.GOSABA, answer, now())


# ---- Reading the forecast ----

def test_rain_counts_only_from_now_and_within_twelve_hours():
    assert fc(hourly()).rain_at() is None  # the rain two hours ago is over
    assert fc(hourly(rain_in=0)).rain_at() and fc(hourly(rain_in=11)).rain_at()
    assert fc(hourly(rain_in=12)).rain_at() is None  # the thirteenth hour is tomorrow's problem
    assert fc(hourly(chance=weather.RAIN_CHANCE)).rain_at()  # a likely shower counts too
    assert fc(hourly(chance=weather.RAIN_CHANCE - 1)).rain_at() is None


def test_gusts_are_compared_with_the_villages_limit(monkeypatch):
    assert weather.GOSABA.gust_kmh == 62 and (weather.GOSABA.lat, weather.GOSABA.lon) == (22.16547, 88.8007)
    assert fc(hourly(gust=62)).gusty() and not fc(hourly(gust=61.9)).gusty()
    assert not fc(hourly(gust=90, gust_in=30)).gusty()  # beyond the next 24 hours
    monkeypatch.setenv("WEATHER_GUST_KMH", "50")
    assert fc(hourly(gust=55)).gusty()
    monkeypatch.setenv("WEATHER_GUST_KMH", "strong")  # a typo keeps the village's own limit
    assert not fc(hourly(gust=55)).gusty()


def test_the_request_names_only_the_village_coordinates(sky):
    asyncio.run(weather.forecast())
    [params] = sky.asked
    assert (params["latitude"], params["longitude"]) == (22.16547, 88.8007) and params["timezone"] == "Asia/Kolkata"
    assert set(params["hourly"].split(",")) == {"precipitation", "precipitation_probability", "wind_gusts_10m"}


@pytest.mark.parametrize("trouble", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"), TimeoutError(),
                                     ValueError("not json"), KeyError("hourly"), OSError("no route")])
def test_any_failure_gives_no_forecast_and_never_raises(sky, trouble):
    sky.answer = trouble
    assert asyncio.run(weather.forecast()) is None


@pytest.mark.parametrize("broken", [{}, {"hourly": {}}, {"hourly": {"time": [], "precipitation": [],
                                                                       "precipitation_probability": [], "wind_gusts_10m": []}}])
def test_an_odd_answer_gives_no_forecast(sky, broken):
    sky.answer = broken
    assert asyncio.run(weather.forecast()) is None


def test_missing_values_count_as_dry_and_calm(sky):
    sky.answer = hourly(rain_in=1, gust=80)
    sky.answer["hourly"]["precipitation"] = [None] * 48
    sky.answer["hourly"]["wind_gusts_10m"] = [None] * 48
    forecast = asyncio.run(weather.forecast())
    assert forecast.rain_at() is None and not forecast.gusty()


def test_a_fresh_forecast_is_reused_and_an_old_one_covers_a_short_outage(sky, monkeypatch):
    first = asyncio.run(weather.forecast())
    assert asyncio.run(weather.forecast()) is first and len(sky.asked) == 1
    first.fetched -= weather.FRESH  # half an hour later: ask again, but the network is down
    sky.answer = httpx.ConnectError("down")
    assert asyncio.run(weather.forecast()) is first and len(sky.asked) == 2
    first.fetched -= 3 * weather.FRESH  # two hours old is too old to warn on
    assert asyncio.run(weather.forecast()) is None


def test_a_demo_forecast_needs_no_network_and_says_it_is_made_up(sky, monkeypatch):
    monkeypatch.setenv("WEATHER_DEMO", "storm")
    forecast = asyncio.run(weather.forecast())
    assert not sky.asked and forecast.demo and forecast.rain_at() and forecast.gusty()
    assert weather.gust_text(forecast).startswith(weather.DEMO_MARK)
    monkeypatch.setenv("WEATHER_DEMO", "maybe")  # anything else is no demo
    assert not weather.demo()


def test_the_demo_clock_gets_no_live_forecast(monkeypatch):
    assert weather.applies(now().date()) and not weather.applies(date(2026, 9, 10))
    monkeypatch.setenv("WEATHER_DEMO", "rain")
    assert weather.applies(date(2026, 9, 10))


# ---- Rain before a spray ----

@pytest.fixture
def real_day(farm):
    today = now().date()
    state.set_today(USER, None)
    farm.raw = dict(RAW, diagnosis_id="brown_spot", when=today.isoformat(), speak="বাদামি দাগ রোগ মনে হচ্ছে। আজ স্প্রে করুন।")
    return today


def test_rain_soon_warns_first_and_moves_the_spray_but_keeps_the_dose(real_day, sky):
    sky.answer = hourly(rain_in=4)
    m = say(ROW_3)
    first = spoken()
    assert first.startswith("সুশীল, বৃষ্টির পূর্বাভাস আছে, আজ স্প্রে করবেন না।") and len(first) <= guardrails.MAX_SPOKEN
    assert "আগামীকাল" in first and "আজ স্প্রে করুন" not in first
    card, line = written(m)
    assert card == f"🏪 দোকানে দেখান: {T['brown_spot']['product']} — ১৩০ মিলিলিটার"  # bought now, sprayed after the rain
    assert line.startswith(f"👉 {weather.AFTER_RAIN} — আগামীকাল") and line.count("👉") == 1
    assert details(m).startswith("বৃষ্টির পূর্বাভাস আছে, আজ স্প্রে করবেন না।")


def test_rain_in_lite_mode_is_the_first_line_to_read(real_day, sky):
    state.set_lite(USER, True)
    sky.answer = hourly(rain_in=2)
    [text] = written(say(ROW_3))
    assert text.startswith("সুশীল, 🌧️ বৃষ্টির পূর্বাভাস আছে, আজ স্প্রে করবেন না।") and "১৩০ মিলিলিটার" in text
    assert text.rstrip().endswith(f"{weather.AFTER_RAIN}।")


def test_a_dry_forecast_changes_nothing(real_day, sky):
    m = say(ROW_3)
    assert "বৃষ্টি" not in spoken() and written(m)[1].startswith("👉 নদীর ধারের জমিতে স্প্রে করুন — আজ") and sky.asked


@pytest.mark.parametrize("trouble", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"), ValueError("bad json")])
def test_no_forecast_still_gives_the_whole_reply(real_day, sky, trouble):
    sky.answer = trouble
    m = say(ROW_3)
    card, line = written(m)
    assert "১৩০ মিলিলিটার" in card and line.startswith("👉 নদীর ধারের জমিতে স্প্রে করুন — আজ") and "বৃষ্টি" not in spoken()


def test_a_forecast_that_crashes_still_gives_the_whole_reply(real_day, monkeypatch):
    monkeypatch.setattr(weather, "_read", lambda *a: 1 / 0)
    m = say(ROW_3)
    assert "১৩০ মিলিলিটার" in written(m)[0]


def test_without_a_spray_dose_open_meteo_is_not_asked(real_day, sky, farm):
    sky.answer = hourly(rain_in=1)
    farm.raw = dict(farm.raw, diagnosis_id="unknown", confidence="low", speak="ক্ষেতটা দেখে জানান।")
    say("পাতায় কিছু একটা হয়েছে।")
    assert not sky.asked and "বৃষ্টি" not in spoken()


def test_on_the_demo_clock_open_meteo_is_never_asked(farm, sky):
    farm.raw = dict(RAW, diagnosis_id="brown_spot")
    m = say(ROW_3)
    assert not sky.asked and "১৩০ মিলিলিটার" in written(m)[0]


def test_a_demo_rain_works_on_the_demo_clock_and_is_marked(farm, sky, monkeypatch):
    monkeypatch.setenv("WEATHER_DEMO", "rain")
    farm.raw = dict(RAW, diagnosis_id="brown_spot")
    say(ROW_3)
    assert spoken().startswith(f"সুশীল, {weather.DEMO_MARK}বৃষ্টির পূর্বাভাস আছে") and not sky.asked


def test_the_banned_warning_still_comes_with_the_rain_warning():
    answer = advisor.Answer("পরামর্শ।", "স্প্রে করুন", DAY, treatment=T["brown_spot"], warning=advisor.BANNED_SPOKEN)
    rainy = weather.hold_spray(answer, fc(hourly(rain_in=0)), DAY)
    assert rainy.warning.startswith("বৃষ্টির পূর্বাভাস আছে") and advisor.BANNED_SPOKEN in rainy.warning
    assert rainy.treatment is answer.treatment and rainy.when == DAY + timedelta(days=1)
    assert weather.hold_spray(answer, None, DAY) is answer and weather.hold_spray(answer, fc(hourly()), DAY) is answer


# ---- Storm alerts from the forecast ----

@pytest.fixture
def phones(monkeypatch):
    w = SimpleNamespace(sent=AsyncMock(), voice=AsyncMock())
    w.bot = SimpleNamespace(send_message=w.sent, send_voice=w.voice)
    monkeypatch.setattr(speech, "speak", AsyncMock(return_value=b"OggS"))
    return w


def farmer(user: int, name: str, words: list[str] = (), demo: date | None = None) -> None:
    state.set_consent(user, True)
    state.set_name(user, name)
    state.set_today(user, demo)
    for said in words:
        memory.remember(user, said, demo or now().date() - timedelta(days=30))


def texts(w, user: int) -> list[str]:
    return [c.args[1] for c in w.sent.await_args_list if c.args[0] == user]


def test_strong_gusts_send_each_farmer_the_playbook_with_their_flooded_plot_first(phones, sky):
    farmer(7, "রহিম", ["আমার পুকুরের পাশের জমিটা গতবার আইলায় ডুবে গিয়েছিল।", "আমার উঁচু জমিতে আমন ধান।"])
    state.add_plots(7, [{"name": "পুকুরের পাশের", "size": None, "unit": None, "crop": "ধান"},
                        {"name": "উঁচু", "size": None, "unit": None, "crop": "ধান"}])
    farmer(8, "সীমা")
    sky.answer = hourly(gust=85, gust_in=9)
    assert sorted(asyncio.run(bot.weather_alerts(phones.bot))) == [7, 8]
    [line] = texts(phones, 7)
    assert line.startswith("👉 পুকুরের পাশের") and "আজ" in line
    said = speech.speak.await_args_list[0].args[0]
    assert said.startswith("রহিম, ঝড়ের সতর্কতা") and len(said) <= guardrails.MAX_SPOKEN
    for user in (7, 8):
        assert state.profile(user)["storm_alert"] == now().date().isoformat() and state.profile(user)["next_kind"] == "storm"


def test_the_alert_text_gives_the_forecast_and_drops_i_dont_know_when(phones, sky):
    farmer(7, "রহিম")
    state.set_lite(7, True)
    sky.answer = hourly(gust=85, gust_in=9)
    asyncio.run(bot.weather_alerts(phones.bot))
    [text] = texts(phones, 7)
    assert "⛈️ আবহাওয়ার পূর্বাভাস: গোসাবা এলাকায়" in text and "ঘণ্টায় ৮৫ কিলোমিটার" in text
    assert storm.NO_FORECAST not in text and "রেডিও আর সরকারি সতর্কবার্তাও শুনুন" in text
    assert storm.STEPS["delay"]["do_bn"] in text and "৪৮ ঘণ্টা" in text  # 48 hours without a spray


def test_an_alert_goes_out_once_per_storm_and_then_holds_the_spray(phones, sky, farm):
    state.set_today(USER, None)
    sky.answer = hourly(gust=70)
    assert USER in asyncio.run(bot.weather_alerts(phones.bot))
    assert asyncio.run(bot.weather_alerts(phones.bot)) == []  # same storm: not again
    farm.raw = dict(RAW, diagnosis_id="brown_spot", when=now().date().isoformat())
    m = say(ROW_3)
    assert bot.STORM_HOLD in spoken() and not any(t.startswith("🏪") for t in written(m))


@pytest.mark.parametrize("answer", [hourly(gust=40), httpx.ConnectError("down"), {}])
def test_calm_or_no_forecast_sends_nothing(phones, sky, answer):
    farmer(7, "রহিম")
    sky.answer = answer
    assert asyncio.run(bot.weather_alerts(phones.bot)) == [] and not phones.sent.await_count


def test_only_real_farmers_who_said_yes_on_the_real_date_are_warned(phones, sky):
    farmer(7, "রহিম")
    farmer(8, "সীমা", demo=date(2026, 9, 10))  # playing September: today's forecast is not theirs
    farmer(-3, "বানানো")
    state.set_consent(9, False)
    sky.answer = hourly(gust=85)
    assert asyncio.run(bot.weather_alerts(phones.bot)) == [7]
    assert len(sky.asked) == 1  # one request for the village, however many farmers


def test_one_farmer_who_blocked_the_bot_does_not_stop_the_others(phones, sky):
    from telegram.error import Forbidden
    farmer(7, "রহিম")
    farmer(8, "সীমা")
    phones.voice.side_effect = lambda user, *a, **k: (_ for _ in ()).throw(Forbidden("blocked")) if user == 7 else SimpleNamespace(voice=None)
    phones.sent.side_effect = lambda user, *a, **k: (_ for _ in ()).throw(Forbidden("blocked")) if user == 7 else SimpleNamespace(delete=AsyncMock())
    sky.answer = hourly(gust=85)
    assert asyncio.run(bot.weather_alerts(phones.bot)) == [8] and not state.profile(7)["storm_alert"]


def test_the_ticker_looks_at_the_forecast_and_survives_a_bad_round(phones, sky, monkeypatch):
    farmer(7, "রহিম")
    sky.answer = hourly(gust=85)
    calls = []
    real = bot.weather_alerts

    async def flaky(b):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("one bad round")
        return await real(b)
    monkeypatch.setattr(bot, "weather_alerts", flaky)
    monkeypatch.setattr(bot, "TICK", 0.01)
    monkeypatch.setattr(bot, "WEATHER_EVERY", timedelta(0))

    async def run():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(bot._tick(phones.bot), 0.3)
    asyncio.run(run())
    assert len(calls) >= 2 and state.profile(7)["storm_alert"]
