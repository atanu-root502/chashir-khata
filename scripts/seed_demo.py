"""Fill the demo village with three made-up farmers. Test data only: no real people.

    .venv/bin/python scripts/seed_demo.py            create or reset them (about a minute)
    .venv/bin/python scripts/seed_demo.py --remove   erase them and their memory

Their ids are negative, which no Telegram user has, so the bot can never send a message to a stranger. Only these three
farmers and this one village are touched. Dates fit the demo clock: use /date 2026-09-20 as the worker.
"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

from src.memory import memory
from src.server import guardrails, state

VILLAGE, CODE = "গোসাবা কৃষক সংঘ", "GOSABA"
DAY = date(2026, 9, 5)


def _plot(name: str, bigha: float, crop: str) -> dict:
    return {"name": name, "size": bigha, "unit": "bigha", "crop": crop}


FARMERS = [
    {"id": -1001, "name": "বর্ষা বিশ্বাস", "next": (date(2026, 9, 24), "look"),
     "plots": [_plot("স্কুলের পাশের জমি", 1, "ধান"), _plot("নদীর ধারের জমি", 2, "ধান")],
     "said": [("আমার স্কুলের পাশের জমিতে স্বর্ণ ধান।", DAY), ("আমার নদীর ধারের জমিতেও স্বর্ণ ধান, দুই বিঘা।", DAY),
              ("গত বছর আইলায় নদীর ধারের জমি ডুবে গিয়েছিল।", DAY)]},
    {"id": -1002, "name": "গোপাল মণ্ডল", "next": (date(2026, 9, 15), "look"),
     "plots": [_plot("রাস্তার পাশের জমি", 3, "ধান")],
     "said": [("আমার রাস্তার পাশের তিন বিঘা জমিতে ধান।", DAY), ("আজ রাস্তার পাশের জমিতে প্রপিকোনাজোল স্প্রে করেছি।", date(2026, 9, 8))]},
    {"id": -1003, "name": "অঞ্জলি মণ্ডল", "next": (date(2026, 9, 12), "look"),
     "plots": [_plot("হাটের পাশের জমি", 1, "আলু"), _plot("খালের ধারের জমি", 1.5, "ধান")],
     "said": [("আমার হাটের পাশের জমিতে আলু চাষ করি।", DAY), ("আমার খালের ধারের জমিতে ধান।", DAY),
              ("খালের ধারের জমি নিচু, ভারী বৃষ্টিতে জল জমে যায়।", date(2026, 9, 6))]},
]


def remove(farmers: list[dict] = FARMERS) -> None:
    for f in farmers:
        assert state.is_synthetic(f["id"]), "only made-up farmers may be erased here"
        memory.forget(f["id"])
        state.clear(f["id"])


def seed(farmers: list[dict] = FARMERS, village: str = VILLAGE, code: str = CODE) -> int:
    """Each farmer's sentences go only into that farmer's own Geniffy space. Returns the village's id."""
    remove(farmers)
    tenant, waiting = state.add_tenant(village, code), []
    for f in farmers:
        state.set_consent(f["id"], True)
        state.set_name(f["id"], f["name"])
        state.join(f["id"], tenant)
        state.set_share(f["id"], tenant, True)  # as if they had pressed yes
        state.add_plots(f["id"], f["plots"])
        state.set_next(f["id"], *f["next"])
        waiting += [(f["id"], memory.remember(f["id"], guardrails.clean(words), day)) for words, day in f["said"]]
    for farmer_id, source in waiting:
        memory.space_for(farmer_id).sources.wait(source.id)
    return tenant


if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    if sys.argv[1:] == ["--remove"]:
        remove()
        print("Erased the three made-up farmers.")
    elif sys.argv[1:]:
        raise SystemExit(__doc__)
    else:
        seed()
        print(f"Ready: {VILLAGE}, join code {CODE}, {len(FARMERS)} made-up farmers.\n"
              f"To be its worker, put WORKER_IDS=<your telegram_id>:{CODE} in .env and restart the bot.")
