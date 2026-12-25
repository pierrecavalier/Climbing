"""Draw the figures of ``report.tex`` into ``rapport/figures/``, and their French
versions, for ``rapport.tex``, into ``rapport/figures/fr/``.

Usage, from the root of the repository::

    uv run python rapport/figures.py

Charts only show aggregates of the local database. The wall is a drawing, made
from random shapes: no Arkose photo is used.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.patches import Polygon, Rectangle
from matplotlib.text import Text

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(__file__).resolve().parent / "figures"

INK, MUTED, GRID, NEUTRAL = "#191919", "#666666", "#e4e4e4", "#b4b4b4"
BLUE, ORANGE = "#257de0", "#f47230"
LEVELS = {
    3: ("Yellow", "#f2a600"),
    4: ("Green", "#008a17"),
    5: ("Blue", "#257de0"),
    6: ("Red", "#ec4647"),
    7: ("Black", "#333333"),
    8: ("Violet", "#6a4ce2"),
}

FRENCH = {
    "Yellow": "Jaune",
    "Green": "Vert",
    "Blue": "Bleu",
    "Red": "Rouge",
    "Black": "Noir",
    "Violet": "Violet",
    "1. The photo": "1. La photo",
    "2. Every object outlined": "2. Les objets découpés",
    "3. One boulder, without colour": "3. Un bloc, sans couleur",
    "Slab": "Dalle",
    "Vertical": "Vertical",
    "Slight overhang": "Léger dévers",
    "Overhang": "Dévers",
    "Steep overhang": "Fort dévers",
    "Upper body": "Haut du corps",
    "Balance and feel": "Placement, sensation",
    "Wall code": "Code du mur",
    "Boulders with this style": "Blocs portant ce style",
    "Share of the level": "Part du niveau",
    "Sub-grade": "Sous-cote",
    "Before the clean-up": "Avant le nettoyage",
    "After": "Après",
    "Holds found per boulder (mean)": "Prises trouvées par bloc (moyenne)",
    "Gym only": "Salle seule",
    "Whole photo": "Photo entière",
    "Boulder without colour": "Bloc sans couleur",
    "Same, with styles and wall": "Idem, avec styles et mur",
    "Level known": "Niveau connu",
    "Mean error, in grades out of 30": "Erreur moyenne, en cotes sur 30",
    "Always the mean": "Toujours la moyenne",
    "Sectors kept aside": "Secteurs mis de côté",
    "Training boulders": "Blocs d'entraînement",
    "Passes over the training boulders": "Passages sur les blocs d'entraînement",
    "Squared error": "Erreur au carré",
    "Network, level known": "Réseau, niveau connu",
    "Without photo": "Sans photo",
    "Without photo + network": "Sans photo + réseau",
    "Target set beforehand: 0.30": "Seuil fixé avant l'essai : 0,30",
    "Rank correlation with the true sub-grade": (
        "Corrélation de rang avec la vraie sous-cote"
    ),
    "Success, first 7 days": "Réussite à 7 jours",
    "Sub-grade given by the setter at opening": (
        "Sous-cote donnée par l'ouvreur à l'ouverture"
    ),
}

plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "DejaVu Sans"],
        "font.size": 9,
        "text.color": INK,
        "axes.labelcolor": MUTED,
        "axes.edgecolor": NEUTRAL,
        "axes.linewidth": 0.6,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "xtick.major.size": 0,
        "ytick.major.size": 0,
        "lines.linewidth": 1.6,
        "lines.solid_capstyle": "round",
        "pdf.fonttype": 42,
    }
)


def french(text):
    if text in FRENCH:
        return FRENCH[text]
    if text in FRENCH.values():
        return text  # an axis shared by several charts is seen several times
    text = re.sub(r"(\d)\.(\d)", r"\1,\2", text)
    text = re.sub(r"(\d)%", "\\1\N{NO-BREAK SPACE}%", text).replace(" to ", " à ")
    if re.search("[A-Za-z]{2}", text):
        raise KeyError(f"no French for {text!r}")
    return text


def translate(fig):
    fig.canvas.draw()  # writes the labels of the ticks
    for ax in fig.axes:
        limits = ax.axis()
        for axis in (ax.xaxis, ax.yaxis):
            labels = [french(label.get_text()) for label in axis.get_ticklabels()]
            if any(labels):  # hidden on all but one of the charts sharing an axis
                axis.set_ticks(axis.get_ticklocs(), labels)
        ax.axis(limits)
    for text in fig.findobj(Text):
        text.set_text(french(text.get_text()))


def save(fig, name):
    for folder in (OUT, OUT / "fr"):
        if folder != OUT:
            translate(fig)
        # no date in the file: the same data gives the same bytes
        fig.savefig(
            folder / f"{name}.pdf", bbox_inches="tight", metadata={"CreationDate": None}
        )
    plt.close(fig)


def names(text):
    return json.loads(text) if isinstance(text, str) else []


def grade_scale():
    fig, ax = plt.subplots(figsize=(6.3, 0.95))
    for level, (name, colour) in LEVELS.items():
        for sub in range(1, 6):
            grade = (level - 3) * 5 + sub
            ax.add_patch(Rectangle((grade - 0.96, 0), 0.92, 1, color=colour, lw=0))
            ink = INK if level == 3 else "white"
            ax.text(grade - 0.5, 0.5, sub, ha="center", va="center", color=ink)
        middle = (level - 3) * 5 + 2.5
        ax.text(middle, 1.25, name, ha="center", va="bottom")
        ax.text(
            middle,
            -0.25,
            f"{middle - 1.5:.0f} to {middle + 2.5:.0f}",
            ha="center",
            va="top",
            color=MUTED,
        )
    ax.set(xlim=(0, 30), ylim=(-0.9, 1.9))
    ax.axis("off")
    save(fig, "grade_scale")


def blob(rng, x, y, size):
    """A rounded, irregular shape, like a hold."""
    t = np.linspace(0, 2 * np.pi, 60, endpoint=False)
    r = 1 + sum(
        rng.uniform(-0.16, 0.16) * np.cos(k * t + rng.uniform(0, 6.3))
        for k in (2, 3, 4)
    )
    return np.c_[
        x + size * r * np.cos(t) * rng.uniform(0.9, 1.5), y + size * r * np.sin(t)
    ]


def wall_drawing():
    """The same made-up wall seen by the three steps of the pipeline."""
    rng = np.random.default_rng(4)
    holds, centres = [], []
    colours = [3, 5, 6, 7]
    for k, level in enumerate(colours):
        x = 1.1 + 1.6 * k
        for y in np.linspace(0.9, 8.2, 7):
            for _ in range(200):
                p = np.array([x + rng.uniform(-0.9, 0.9), y + rng.uniform(-0.45, 0.45)])
                if 0.6 < p[0] < 6.4 and all(np.hypot(*(p - c)) > 0.95 for c in centres):
                    centres.append(p)
                    holds.append((level, blob(rng, *p, rng.uniform(0.17, 0.34))))
                    break
    volume = np.array([[3.9, 3.9], [5.9, 4.3], [5.2, 5.8]])
    titles = [
        "1. The photo",
        "2. Every object outlined",
        "3. One boulder, without colour",
    ]
    fig, axes = plt.subplots(1, 3, figsize=(6.3, 3.35))
    shades = plt.get_cmap("Set3")
    for step, (ax, title) in enumerate(zip(axes, titles, strict=True)):
        wall = "#efe9df" if step == 0 else "#f3f3f3"
        ax.add_patch(Rectangle((0, 0), 7, 9, color=wall, lw=0, zorder=0))
        if step == 0:
            for y in (3, 6):
                ax.plot([0, 7], [y, y], color="#d8d0c2", lw=0.7, zorder=0.5)
            ax.plot([3.5, 3.5], [0, 9], color="#d8d0c2", lw=0.7, zorder=0.5)
        fill = ["#d9c7a8", shades(8), "#d0d0d0"][step]
        ax.add_patch(
            Polygon(
                volume, facecolor=fill, edgecolor=INK if step == 1 else "none", lw=0.6
            )
        )
        for i, (level, shape) in enumerate(holds):
            if step == 0:
                ax.add_patch(Polygon(shape, color=LEVELS[level][1], lw=0))
            elif step == 1:
                ax.add_patch(
                    Polygon(shape, facecolor=shades(i % 8), edgecolor=INK, lw=0.6)
                )
            elif level == 6:
                ax.add_patch(Polygon(shape, color="#555555", lw=0))
        ax.set(xlim=(0, 7), ylim=(0, 9), aspect="equal")
        ax.set_title(title, fontsize=9, color=INK)
        ax.axis("off")
    fig.tight_layout(w_pad=1.2)
    save(fig, "wall_drawing")


def wall_angles(boulders):
    """Side view of wall codes 1 to 5, above the styles found on each."""
    styles = boulders.route_type_names.map(names)
    codes = boulders.wall_profiles.map(names)
    lines = {
        "Upper body": ("Physique : Haut du corps", BLUE),
        "Balance and feel": ("Placement/Sensation", ORANGE),
    }
    fig, (top, ax) = plt.subplots(
        2, 1, figsize=(6.3, 3.9), sharex=True, height_ratios=[1, 1.7]
    )
    labels = ["Slab", "Vertical", "Slight overhang", "Overhang", "Steep overhang"]
    leans = [14, 0, -13, -30, -50]
    for code, (label, lean) in enumerate(zip(labels, leans, strict=True), start=1):
        dx, dy = np.sin(np.radians(lean)) * 0.85, np.cos(np.radians(lean)) * 0.85
        foot = code - dx / 2
        wall = [(foot, 0), (foot + dx, dy), (foot + dx + 0.09, dy), (foot + 0.09, 0)]
        top.add_patch(Polygon(wall, color="#8a8a8a", lw=0))
        top.plot([code - 0.4, code + 0.4], [0, 0], color=NEUTRAL, lw=1)
        for k in (0.25, 0.5, 0.75):
            top.plot(foot + dx * k - 0.025, dy * k, "o", ms=4, color=INK, mew=0)
        top.text(code, 1.0, label, ha="center", va="bottom")
    top.set(ylim=(-0.05, 1.15), aspect="equal", anchor="S")
    top.axis("off")
    for label, (style, colour) in lines.items():
        share = []
        for code in range(1, 6):
            on = codes.map(lambda c, code=code: code in c) & (styles.map(len) > 0)
            share.append(100 * styles[on].map(lambda s, style=style: style in s).mean())
        ax.plot(range(1, 6), share, "o-", color=colour, ms=5.5, mec="white", mew=1)
        ax.text(5.12, share[-1], label, va="center")
        ax.text(0.9, share[0], f"{share[0]:.0f}%", ha="right", va="center")
        ax.text(5.12, share[-1] - 6.5, f"{share[-1]:.0f}%", va="center")
        print(f"{label}: {np.round(share, 1)}")
    ax.set(xlim=(0.5, 6.1), ylim=(0, 70), xticks=range(1, 6), xlabel="Wall code")
    ax.set_yticks([0, 20, 40, 60], ["0%", "20%", "40%", "60%"])
    ax.set_ylabel("Boulders with this style")
    # drawn by hand to stop before the names on the right
    ax.hlines([20, 40, 60], 0.5, 5.05, color=GRID, lw=0.6, zorder=0)
    ax.set_axisbelow(True)
    fig.tight_layout(h_pad=0.2)
    save(fig, "wall_angles")


def sub_grades(df):
    fig, axes = plt.subplots(1, 6, figsize=(6.3, 1.75), sharey=True)
    for ax, (level, (name, colour)) in zip(axes, LEVELS.items(), strict=True):
        share = df[df.level == level]["sub"].value_counts(normalize=True).sort_index()
        ax.bar(share.index, 100 * share, width=0.72, color=colour)
        ax.set_title(name, fontsize=9, color=INK)
        ax.set(xticks=range(1, 6), xlim=(0.4, 5.6))
        ax.grid(axis="y", color=GRID, lw=0.6)
        ax.set_axisbelow(True)
        ax.spines["left"].set_visible(False)
    axes[0].set_yticks([0, 10, 20, 30], ["0%", "10%", "20%", "30%"])
    axes[0].set_ylabel("Share of the level")
    fig.supxlabel("Sub-grade", fontsize=9, color=MUTED, y=0.06)
    fig.tight_layout(w_pad=0.5)
    save(fig, "sub_grades")


def hold_counts():
    # Mean holds per boulder measured on 2026-12-04 (3139 boulders) and on
    # 2026-12-12 (3394 boulders), before and after commit 793c5be. The first
    # detector is gone, so these cannot be computed again.
    before = [14.3, 12.3, 18.9, 12.1, 26.8, 9.9]
    after = [10.6, 8.2, 11.0, 8.7, 9.0, 5.7]
    fig, ax = plt.subplots(figsize=(5.4, 2.4))
    rows = np.arange(6)[::-1]
    ax.hlines(rows, after, before, color=NEUTRAL, lw=1.6)
    ax.plot(
        before, rows, "o", ms=7, color=NEUTRAL, mec="white", label="Before the clean-up"
    )
    ax.plot(after, rows, "o", ms=7, color=BLUE, mec="white", label="After")
    ax.text(before[4] + 0.8, rows[4], f"{before[4]:.0f}", va="center")
    ax.text(after[4] - 0.8, rows[4], f"{after[4]:.0f}", va="center", ha="right")
    ax.set_yticks(rows, [name for name, _ in LEVELS.values()], color=INK)
    ax.set(xlim=(0, 30), ylim=(-0.6, 5.6), xlabel="Holds found per boulder (mean)")
    ax.grid(axis="x", color=GRID, lw=0.6)
    ax.set_axisbelow(True)
    ax.legend(frameon=False, loc="lower center", bbox_to_anchor=(0.45, 1), ncols=2)
    save(fig, "hold_counts")


def bars(ax, labels, values, digits, highlight=()):
    rows = np.arange(len(labels))[::-1]
    colours = [BLUE if i in highlight else NEUTRAL for i in range(len(labels))]
    ax.barh(rows, values, height=0.52, color=colours)
    for row, value in zip(rows, values, strict=True):
        ax.annotate(
            f"{value:.{digits}f}",
            (value, row),
            xytext=(4, 0),
            textcoords="offset points",
            va="center",
        )
    ax.set_yticks(rows, labels, color=INK)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color=GRID, lw=0.6)


def grade_errors():
    # Scores of examples/grade_model_photos_1_to_30.ipynb.
    fig, ax = plt.subplots(figsize=(5.8, 2.1))
    labels = [
        "Gym only",
        "Whole photo",
        "Boulder without colour",
        "Same, with styles and wall",
        "Level known",
    ]
    bars(ax, labels, [7.23, 6.52, 4.90, 4.60, 1.01], 1, highlight=(1, 2, 3))
    ax.set(xlim=(0, 8), xlabel="Mean error, in grades out of 30")
    save(fig, "grade_errors")


def network(folder):
    # Scores of examples/sub_grade_cnn.ipynb; the curves come from its cache.
    # Several caches may exist after a database update: take the latest one.
    first = max(folder.glob("*_part0.npz"), key=lambda f: f.stat().st_mtime)
    key = first.name.split("_")[0]
    parts = [np.load(folder / f"{key}_part{p}.npz") for p in range(5)]
    log = pd.DataFrame(
        np.mean([p["log"] for p in parts], axis=0), columns=parts[0]["columns"]
    )
    fig, ax = plt.subplots(figsize=(5.4, 2.5))
    constant = log.constant.iloc[0]
    ax.axhline(constant, color=MUTED, lw=1.2, dashes=(5, 3))
    ax.text(1, constant - 0.008, "Always the mean", va="top", color=MUTED)
    for column, label, colour in (
        ("validation", "Sectors kept aside", BLUE),
        ("train", "Training boulders", ORANGE),
    ):
        ax.plot(log.epoch, log[column], color=colour)
        ax.plot(
            log.epoch.iloc[-1],
            log[column].iloc[-1],
            "o",
            ms=6,
            color=colour,
            mec="white",
        )
        ax.text(15.35, log[column].iloc[-1], label, va="center")
    ax.set(xlim=(0.7, 15.3), xticks=[1, 5, 10, 15])
    ax.set(xlabel="Passes over the training boulders", ylabel="Squared error")
    ax.grid(axis="y", color=GRID, lw=0.6)
    save(fig, "network_training")

    fig, ax = plt.subplots(figsize=(5.8, 1.9))
    labels = ["Network, level known", "Without photo", "Without photo + network"]
    bars(ax, labels, [0.109, 0.237, 0.243], 3, highlight=(0, 2))
    ax.axvline(0.30, color=MUTED, lw=1.2, dashes=(5, 3))
    ax.text(0.30, 2.62, "Target set beforehand: 0.30", ha="center", color=MUTED)
    ax.set(xlim=(0, 0.35), ylim=(-0.5, 2.5))
    ax.set_xlabel("Rank correlation with the true sub-grade")
    save(fig, "network_scores")


def success(df):
    """Success in the first week, against the grade given before anyone climbed."""
    df = df[df.day7_sents_ratio.notna() & (df.level >= 5)]
    df = df[df.initial_level == df.level]
    fig, axes = plt.subplots(1, 4, figsize=(6.3, 2.05), sharey=True)
    for ax, (level, group) in zip(axes, df.groupby("level"), strict=True):
        name, colour = LEVELS[level]
        opening = group.initial_sub_grade.astype(int)
        ratio = 100 * group.day7_sents_ratio
        spread = ratio.groupby(opening).quantile([0.25, 0.5, 0.75]).unstack()
        spread = spread[opening.value_counts().sort_index() >= 10]
        ax.fill_between(
            spread.index, spread[0.25], spread[0.75], color=colour, alpha=0.15, lw=0
        )
        ax.plot(
            spread.index, spread[0.5], "o-", color=colour, ms=5, mec="white", mew=0.8
        )
        rho = opening.corr(ratio, method="spearman")
        ax.set_title(name, fontsize=9, color=INK)
        ax.text(5.3, 97, f"ρ = −{abs(rho):.2f}", ha="right", va="top", color=MUTED)
        ax.set(xticks=range(1, 6), xlim=(0.6, 5.4), ylim=(0, 100))
        ax.grid(axis="y", color=GRID, lw=0.6)
        print(f"{name}: {len(group)} boulders, rho {rho:.2f}")
    axes[0].set_yticks([0, 50, 100], ["0%", "50%", "100%"])
    axes[0].set_ylabel("Success, first 7 days")
    fig.supxlabel(
        "Sub-grade given by the setter at opening", fontsize=9, color=MUTED, y=0.05
    )
    fig.tight_layout(w_pad=0.6)
    save(fig, "success")


def main():
    (OUT / "fr").mkdir(parents=True, exist_ok=True)
    path = (ROOT / "data" / "climbing.db").as_posix()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    boulders = pd.read_sql("SELECT * FROM boulders_full", conn)
    df = pd.read_sql(
        "SELECT t.*, b.initial_level, b.initial_sub_grade "
        "FROM training_set t JOIN boulders b USING (id)",
        conn,
    )
    df["sub"] = df.grade_score - (df.level - 3) * 5
    grade_scale()
    wall_drawing()
    wall_angles(boulders)
    sub_grades(df)
    hold_counts()
    grade_errors()
    network(ROOT / "data" / "models" / "cnn")
    success(df)


if __name__ == "__main__":
    main()
