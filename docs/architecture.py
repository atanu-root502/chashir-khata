"""Draws docs/architecture.png. Needs matplotlib, which the bot itself does not use:

    .venv/bin/pip install matplotlib
    .venv/bin/python docs/architecture.py
"""
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Patch

INK, SOFT = "#1f2933", "#52606d"
TELEGRAM, CODE, SERVICE, MEMORY = ("#dbeafe", "#2563eb"), ("#e7f5e9", "#2e7d32"), ("#fff1d6", "#c27803"), ("#efe5fd", "#7c3aed")
W, H = 2.75, 1.5  # a step's box
COLS = [0.4, 3.75, 7.1, 10.45]
TOP, MIDDLE, BOTTOM = 7.05, 4.55, 0.95

fig, ax = plt.subplots(figsize=(18.4, 10.6), dpi=130)
ax.set(xlim=(0, 18.4), ylim=(0, 10.6))
ax.axis("off")


def box(x, y, title, text, color, w=W, h=H, number=None):
    fill, edge = color
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.14", fc=fill, ec=edge, lw=1.8, zorder=2))
    ax.text(x + w / 2, y + h - 0.32, f"{number}. {title}" if number else title, ha="center", va="center", fontsize=13.5, weight="bold", color=INK, zorder=3)
    ax.text(x + w / 2, y + (h - 0.45) / 2, text, ha="center", va="center", fontsize=11.3, color=INK, linespacing=1.35, zorder=3)


def arrow(*points, color=INK):
    """A line through these points, with the head at the last one."""
    if len(points) > 2:
        ax.plot(*zip(*points[:-1]), solid_capstyle="round", color=color, lw=2, zorder=1)
    ax.annotate("", xy=points[-1], xytext=points[-2], zorder=1,
                arrowprops=dict(arrowstyle="-|>", color=color, lw=2, shrinkA=0, shrinkB=0, mutation_scale=18))


def band(y, text):
    ax.text(0.4, y, text, fontsize=14, weight="bold", color=SOFT, va="center")


ax.text(0.4, 10.22, "Chashir Khata: how one voice note becomes advice", fontsize=21, weight="bold", color=INK, va="center")

# One turn: along the top, then back to the farmer.
band(9.55, "A farmer's turn")
box(COLS[0], TOP, "Farmer's voice", "Telegram, and only\nafter consent", TELEGRAM, number=1)
box(COLS[1], TOP, "Speech to text", "Sarvam, Bengali", SERVICE, number=2)
box(COLS[2], TOP, "Guardrails", "private numbers removed,\nabuse turned away", CODE, number=3)
box(COLS[3], TOP, "Recall", "Geniffy briefing\nfor this farmer only", MEMORY, number=4)
box(COLS[3], MIDDLE, "Gemini", "returns JSON: picks an id,\nnever writes a dose", SERVICE, number=5)
box(COLS[2], MIDDLE, "Dose, added by code", "from agronomy.json, after\nlast spray and harvest check", CODE, number=6)
box(COLS[1], MIDDLE, "Text to speech", "Sarvam, after a last\nguardrails check", SERVICE, number=7)
box(COLS[0], MIDDLE, "Voice + shop card", "one line to read, and a\nbutton for the details", TELEGRAM, number=8)
for a, b in zip(COLS, COLS[1:]):
    arrow((a + W, TOP + H / 2), (b, TOP + H / 2))
    arrow((b, MIDDLE + H / 2), (a + W, MIDDLE + H / 2))
arrow((COLS[3] + W / 2, TOP), (COLS[3] + W / 2, MIDDLE + H))

# Geniffy: one space per farmer.
PX, PW, SX, SW = 14.3, 3.75, 14.55, 2.85
ax.add_patch(FancyBboxPatch((PX, 2.95), PW, 6.95, boxstyle="round,pad=0,rounding_size=0.18", fc="#faf7ff", ec=MEMORY[1], lw=1.8, zorder=0))
ax.text(PX + PW / 2, 9.6, "Geniffy memory", ha="center", va="center", fontsize=14.5, weight="bold", color=MEMORY[1])
ax.text(PX + PW / 2, 9.28, "one space per farmer, never merged", ha="center", va="center", fontsize=11.3, color=SOFT)
SPACES = [(7.2, "user_1", "Village A, shares: yes", True), (5.85, "user_2", "Village A, shares: yes", True),
          (4.5, "user_3", "Village A, shares: no", False), (3.15, "user_4", "Village B", False)]
for y, name, text, shared in SPACES:
    h = 1.75 if name == "user_1" else 1.1
    ax.add_patch(FancyBboxPatch((SX, y), SW, h, boxstyle="round,pad=0,rounding_size=0.12", fc=MEMORY[0] if shared else "white",
                                ec=MEMORY[1], lw=1.6, linestyle="-" if shared else "--", zorder=2))
    ax.text(SX + SW / 2, y + h / 2 + 0.2, name, ha="center", va="center", fontsize=13, weight="bold", color=INK, zorder=3)
    ax.text(SX + SW / 2, y + h / 2 - 0.2, text, ha="center", va="center", fontsize=11, color=INK, zorder=3)
arrow((SX, TOP + H / 2), (COLS[3] + W, TOP + H / 2), color=MEMORY[1])
arrow((COLS[2] + W / 2, TOP + H), (COLS[2] + W / 2, 8.82), (SX, 8.82), color=MEMORY[1])
ax.text(COLS[2] + W / 2 + 0.15, 9.03, "remember(): farmer's words, never the bot's reply", fontsize=12, color=MEMORY[1], va="center", weight="bold")

# The village view: only the spaces of consenting farmers of the worker's own village.
band(2.85, "A village worker's view")
box(COLS[0], BOTTOM, "Village worker", "/village, /alert", TELEGRAM)
box(COLS[1], BOTTOM, "Who may I see?", "SQLite: same village\n(tenant), both consents", CODE)
box(COLS[2], BOTTOM, "Village view", "reads each space alone,\none after another", CODE, w=COLS[3] + W - COLS[2])
arrow((COLS[0] + W, BOTTOM + H / 2), (COLS[1], BOTTOM + H / 2))
arrow((COLS[1] + W, BOTTOM + H / 2), (COLS[2], BOTTOM + H / 2))
RAIL = 17.75
start = (COLS[3] + W, BOTTOM + H / 2)
for y in (6.4, 7.75):
    arrow(start, (RAIL, start[1]), (RAIL, y), (SX + SW, y), color=CODE[1])
ax.text(PX + 0.02, start[1] - 0.3, "only user_1 and user_2 are opened", fontsize=11.6, color=CODE[1], va="center", weight="bold")

ax.legend(handles=[Patch(fc=f, ec=e, lw=1.6, label=t) for (f, e), t in ((TELEGRAM, "Telegram"), (CODE, "our code"), (SERVICE, "outside AI service"),
                                                                       (MEMORY, "Geniffy"))],
          loc="lower left", bbox_to_anchor=(0.012, 0.005), ncol=4, frameon=False, fontsize=12)
fig.subplots_adjust(0, 0, 1, 1)
fig.savefig(Path(__file__).with_name("architecture.png"), facecolor="white")
