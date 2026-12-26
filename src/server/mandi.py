"""Mandi prices from mandi_prices.json. They are simulated sample data, and every text and voice note says so."""
import json
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from src.server import advisor

BOOK = json.loads(Path(__file__).with_name("mandi_prices.json").read_text("utf-8"))
CROPS = BOOK["crops"]
ALERT_PERCENT = 5  # an alert goes out only when a price moved by more than this
SAMPLE = "⚠️ নমুনা দাম, আসল নয়। এই দাম দেখে কেনাবেচা করবেন না।"
SPOKEN_SAMPLE = "এগুলো নমুনা দাম, আসল নয়। এই দাম দেখে কেনাবেচা করবেন না।"
STEP = "নমুনা দাম, আসল নয়: বেচার আগে মান্ডিতে ফোন করে আসল দাম জেনে নিন"


@dataclass
class Move:
    crop: str  # paddy, mustard or potato
    mandi: str
    previous: float
    now: float

    @property
    def percent(self) -> float:
        return (self.now - self.previous) * 100 / self.previous

    @property
    def change(self) -> str:
        return f"{advisor.bengali_number(round(abs(self.percent), 1))}% {'বেড়েছে' if self.percent > 0 else 'কমেছে'}"


def prices() -> list[Move]:
    return [Move(crop, m["name_bn"], p["previous"], p["now"]) for crop in CROPS for m in BOOK["mandis"]
            if (p := m["prices"].get(crop))]


def big_moves(crops: Collection[str] = CROPS) -> list[Move]:
    """Prices that moved by more than ALERT_PERCENT, the largest first."""
    return sorted((m for m in prices() if m.crop in crops and abs(m.percent) > ALERT_PERCENT), key=lambda m: -abs(m.percent))


def table() -> str:
    lines = [SAMPLE, f"📊 {advisor.bengali_date(date.fromisoformat(BOOK['date']))}, {BOOK['unit_bn']}"]
    for crop, name in CROPS.items():
        rows = [f"• {m.mandi}: {advisor.bengali_number(m.now)}" + (f" ({m.change})" if m.now != m.previous else "")
                for m in prices() if m.crop == crop]
        lines.append("\n".join([f"🌾 {name}", *rows]))
    return "\n\n".join(lines)


def answer(words: str, today: date) -> advisor.Answer:
    """A price question in the chat: the sample table to read, one crop's best sample price to hear. Always marked sample."""
    crop = next((c for c, name in CROPS.items() if name in words or c in words.lower()), "paddy")
    rows = [m for m in prices() if m.crop == crop]
    best = max(rows, key=lambda m: m.now)
    speak = (f"নমুনা দাম, আসল নয়: {CROPS[crop]} {best.mandi} মান্ডিতে {advisor.bengali_number(best.now)} টাকা কুইন্টাল। "
             "বেচার আগে আসল দাম জেনে নিন।")
    more = [(0, SPOKEN_SAMPLE), *((1, f"{CROPS[crop]}, {m.mandi}: {advisor.bengali_number(m.now)} {BOOK['unit_bn']}।") for m in rows)]
    return advisor.Answer(table(), STEP, today, speak=speak, whole=True, more=more, intent="market")


def alert(moves: list[Move], village: str, today: date) -> advisor.Answer:
    """What a farmer gets. moves are only for crops they grow."""
    rows = [f"• {CROPS[m.crop]}, {m.mandi}: {advisor.bengali_number(m.previous)} থেকে {advisor.bengali_number(m.now)}, {m.change}" for m in moves]
    top = moves[0]
    more = [(0, SPOKEN_SAMPLE), *((i, f"{row[2:].replace('%', ' শতাংশ')}।") for i, row in enumerate(rows))]
    return advisor.Answer(f"📊 {village}: আপনার ফসলের বাজারদর বদলেছে। দাম {BOOK['unit_bn']}।", STEP, today,
                          speak=f"নমুনা দাম, আসল নয়: {top.mandi} মান্ডিতে {CROPS[top.crop]}, দাম {top.change.replace('%', ' শতাংশ')}। আজই আসল দাম জেনে নিন।", whole=True, more=more,
                          plan=["\n".join(rows), SAMPLE])
