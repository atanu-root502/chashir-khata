"""Live: the demo village in real Geniffy spaces, under ids used only here, and one spoken alert. Synthetic farmers only."""
import asyncio
import importlib.util
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app import bot
from src.memory import memory
from src.server import guardrails, speech, state, storm, village
from test_bot import message, texts

pytestmark = pytest.mark.live
WORKER, DAY = 900, date(2026, 9, 20)


def test_the_demo_village_works_end_to_end():
    spec = importlib.util.spec_from_file_location("seed_demo", Path(bot.__file__).parents[2] / "scripts" / "seed_demo.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    mine = [f | {"id": f["id"] - 8000} for f in script.FARMERS]  # never the real demo farmers
    flooded, sprayed, hidden = mine
    try:
        tenant = script.seed(mine)
        state.set_share(hidden["id"], tenant, False)
        state.sync_workers(f"{WORKER}:{script.CODE}")
        state.set_today(WORKER, DAY)

        def run(handler, *args):
            m = message()
            asyncio.run(handler(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=WORKER)),
                                SimpleNamespace(args=list(args), bot=SimpleNamespace(send_message=AsyncMock(), send_voice=AsyncMock()))))
            return "\n\n".join(texts(m))

        seen = run(bot.show_village)
        print(seen)
        assert flooded["name"] in seen and sprayed["name"] in seen and hidden["name"] not in seen and "খালের" not in seen
        assert "নদীর ধারের জমি: ধান 🌊" in seen and "রাস্তার পাশের জমি: ধান\n" in seen and "স্কুলের পাশের জমি: ধান\n" in seen
        assert "💊 শেষ স্প্রে: ৮ সেপ্টেম্বর, প্রপিকোনাজোল" in seen and "আইলায়" in seen and "বাকি পড়ে আছে: ১ জনের" in seen

        alert = run(bot.send_alert, "cyclone", "কাল", "বিকেলে", "ঝড়", "আসতে", "পারে")
        print(alert)
        assert hidden["name"] not in alert and "আগে নদীর ধারের জমি" in alert and "আগে রাস্তার পাশের জমি" in alert

        [farmer] = [f for f in state.shared_farmers(WORKER) if f["telegram_id"] == flooded["id"]]
        view = village.look(farmer, memory.everything_said(flooded["id"]), "", DAY)
        spoken = guardrails.voice(village.storm_alert(view, script.VILLAGE, "কাল ঝড় আসতে পারে", DAY).voice(DAY), view.name)
        ogg = asyncio.run(speech.speak(spoken))
        print(spoken, guardrails.size(ogg))
        assert ogg[:4] == b"OggS" and storm.STEPS["delay"]["say_bn"] in spoken
    finally:
        script.remove(mine)
