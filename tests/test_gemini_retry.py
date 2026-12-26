"""Offline: which Gemini models are tried, and what happens on HTTP 429, HTTP 503 and network trouble."""
import asyncio
import json
from datetime import date

import httpx
import pytest

from src.server import advisor

TODAY = date(2026, 12, 11)
LITE, BACKUP = "gemini-3.5-flash-lite", "gemini-3.6-flash"
GOOD = {"intent": "farm_question", "advice": "ক্ষেত ভালো আছে।", "speak": "ক্ষেত ভালো আছে।", "next_step": "ক্ষেত আবার দেখুন",
        "when": "2026-12-14", "diagnosis_id": "unknown", "confidence": "low", "last_spray_date": "", "harvest_date": "", "plot_acre": 0,
        "plot_bigha": 0, "plot_katha": 0, "changed": "none", "old_fact": "", "spray_fact": "", "plots_heard": []}
OK = httpx.Response(200, json={"steps": [{"type": "model_output", "content": [
    {"type": "text", "text": json.dumps(GOOD)}]}]})


def busy(**headers):
    return httpx.Response(429, headers={k.replace("_", "-"): v for k, v in headers.items()})


@pytest.fixture
def ask(monkeypatch):
    """Run one turn against scripted replies; returns the answer, the models called and the waits."""
    monkeypatch.delenv("GEMINI_MODELS", raising=False)

    def run(*replies):
        script, models, waits = iter(replies), [], []

        async def post(request, seconds):
            models.append(request["model"])
            reply = next(script)
            if isinstance(reply, Exception):
                raise reply
            return reply

        async def sleep(seconds):
            waits.append(seconds)
        monkeypatch.setattr(advisor, "_post", post)
        monkeypatch.setattr(advisor.asyncio, "sleep", sleep)
        return asyncio.run(advisor.advise("", "ধান", TODAY)), models, waits
    return run


def test_model_order_and_override(monkeypatch):
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    assert [a[0] for a in advisor.attempts()] == [LITE, BACKUP]
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash, gemini-3.5-flash-lite")
    assert [a[0] for a in advisor.attempts()] == ["gemini-3.8-flash", LITE]


def test_429_waits_and_retries_the_same_model(ask):
    answer, models, waits = ask(busy(retry_after="7"), OK)
    assert (answer.advice, models, waits) == (GOOD["advice"], [LITE, LITE], [7])


def test_a_second_429_falls_back(ask):
    answer, models, waits = ask(busy(), busy(), OK)
    assert (answer.advice, models, waits) == (GOOD["advice"], [LITE, LITE, BACKUP], [advisor.BUSY_WAIT])


def test_a_spent_daily_quota_falls_back_at_once(ask):
    answer, models, waits = ask(busy(retry_after="60860"), OK)
    assert (answer.advice, models, waits) == (GOOD["advice"], [LITE, BACKUP], [])


def test_other_errors_are_not_retried(ask):
    for error in (httpx.Response(500), advisor.AdvisorError("DecodingError")):
        _, models, waits = ask(error, OK)
        assert (models, waits) == ([LITE, BACKUP], [])


OVERLOADED, SLOW = httpx.Response(503), advisor.GeminiOffline("TimeoutError")


@pytest.mark.parametrize("trouble", [OVERLOADED, SLOW])
def test_overload_and_timeouts_retry_the_same_model_with_backoff(ask, trouble):
    answer, models, waits = ask(trouble, trouble, trouble, OK)
    assert (answer.advice, models, waits) == (GOOD["advice"], [LITE] * 4, [2, 4, 8])


def test_after_three_retries_the_next_model_then_the_safe_fallback(ask):
    answer, models, waits = ask(*[SLOW, OVERLOADED] * 4)
    assert (models, waits) == ([LITE] * 4 + [BACKUP] * 4, [2, 4, 8] * 2)
    assert answer.advice == advisor.FALLBACK_ADVICE and answer.treatment is None


def test_only_when_no_model_can_be_reached_is_it_a_network_problem(ask):
    with pytest.raises(advisor.GeminiOffline):
        ask(*[SLOW] * 8)
    answer, *_ = ask(*[SLOW] * 4, httpx.Response(500))
    assert answer.advice == advisor.FALLBACK_ADVICE


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.ReadError])
def test_timeouts_and_lost_connections_count_as_offline(monkeypatch, error):
    async def slow(*_, **__):
        raise error("lost")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(httpx.AsyncClient, "post", slow)
    with pytest.raises(advisor.GeminiOffline):
        asyncio.run(advisor._post({}, 1))


def test_the_farmer_is_told_only_when_there_is_a_retry(ask):
    told = []

    async def tell():
        told.append(1)
    token = advisor.on_wait.set(tell)
    try:
        ask(OK)
        assert not told
        ask(OVERLOADED, OK)
        assert told
    finally:
        advisor.on_wait.reset(token)
