"""Offline: the code is where the README says it is, and both ways to start the bot work."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.app import bot

ROOT = Path(bot.__file__).parents[2]


@pytest.mark.parametrize("command", [["bot.py"], ["-m", "src.app.bot"]])
def test_both_commands_start_the_bot(tmp_path, command):
    """In a copy without .env, so that it stops at the missing keys and never reaches Telegram."""
    shutil.copytree(ROOT / "src", tmp_path / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "bot.py", tmp_path)
    env = {k: v for k, v in os.environ.items() if k not in bot.KEYS}
    run = subprocess.run([sys.executable, *command], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 1 and run.stderr.strip() == f"Missing in .env: {', '.join(bot.KEYS)}"


def test_only_src_memory_uses_the_geniffy_sdk():
    users = {f.relative_to(ROOT).as_posix() for f in [ROOT / "bot.py", *(ROOT / "src").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]
             if re.search(r"^\s*(?:from|import) geniffy\b", f.read_text("utf-8"), re.M)}
    assert users == {"src/memory/memory.py"}


def test_the_database_stays_in_the_project_folder():
    """Moving it would lose every farmer's consent. Read in a new process, because the tests use their own database."""
    run = subprocess.run([sys.executable, "-c", "from src.server import state; print(state.PATH)"], cwd=ROOT, capture_output=True, text=True, check=True)
    assert Path(run.stdout.strip()) == ROOT / "state.sqlite3"


@pytest.mark.parametrize("page", ["README.md", "DEMO.md"])
def test_every_local_link_leads_somewhere(page):
    links = re.findall(r"\]\((?!https?://|#)([^)#\s]+)", (ROOT / page).read_text("utf-8"))
    assert not [link for link in links if not (ROOT / link).exists()]
