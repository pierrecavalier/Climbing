"""Grade prediction without photos: the scores a photo model has to beat.

Usage::

    uv run climbing-baseline          # prints a Markdown table

.. rubric:: What is predicted

The **sub-grade within the level** (1 to 5). The level itself is not worth
predicting: in Arkose gyms the holds have the colour of the level
(``hold_color``), so it can be read on the photo. The level is therefore an
input, and the target is ``grade_score - (level - 3) * 5``.

.. rubric:: Predictors compared

- **always 3**: the middle sub-grade, the score of a model that knows nothing;
- **mean per level**: the average sub-grade of the level;
- **styles + wall + gym**: a ridge regression on the boulder's styles, its
  sector's wall-profile codes, its level and its gym, i.e. everything known
  about a boulder except its photo and the people's opinions;
- **setter's grade**: the sub-grade given by the setter at opening
  (``initial_grade_score``), shifted to the final level;
- **auto-grading**: Arkose's suggestion, only for the boulders that have one,
  next to the setter's grade on the same boulders.

The models are scored with cross-validation **grouped by sector**: boulders of
a sector are set together and share a wall, so they are never split between
training and test (this would flatter the models).

.. rubric:: Metrics

- ``MAE``: mean absolute error of the raw prediction, in sub-grades;
- ``exact``: share of predictions that are right once rounded to a sub-grade.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.model_selection import GroupKFold, cross_val_predict

from climbing.database import db

#: Regularisation of the ridge regression (chosen by hand, not critical).
RIDGE_ALPHA = 3.0


def load(conn: sqlite3.Connection) -> pd.DataFrame:
    """The ``training_set`` view (see :mod:`climbing.database.db`), plus the target
    column ``sub``."""
    df = pd.read_sql("SELECT * FROM training_set", conn)
    df["sub"] = df["grade_score"] - (df["level"] - 3) * 5
    return df


def _multi_hot(column: pd.Series, prefix: str) -> pd.DataFrame:
    """One 0/1 column per value found in a column of JSON lists."""
    lists = column.map(lambda s: json.loads(s) if s else [])
    keys = sorted({k for values in lists for k in values}, key=str)
    return pd.DataFrame(
        [[int(k in values) for k in keys] for values in lists],
        columns=[f"{prefix}{k}" for k in keys],
        index=column.index,
    )


def features(df: pd.DataFrame) -> pd.DataFrame:
    """Photo-free inputs: styles, wall-profile codes, level and gym, as 0/1
    columns.

    Styles are taken by name (``route_type_names``), which is the same in all
    gyms, unlike the codes.
    """
    return pd.concat(
        [
            _multi_hot(df["route_type_names"], "style: "),
            _multi_hot(df["wall_profiles"], "wall: "),
            pd.get_dummies(df["level"], prefix="level").astype(int),
            pd.get_dummies(df["gym"], prefix="gym").astype(int),
        ],
        axis=1,
    )


def _scores(name: str, pred, y) -> dict:
    pred, y = np.asarray(pred, dtype=float), np.asarray(y, dtype=float)
    rounded = np.clip(np.rint(pred), 1, 5)
    return {
        "predictor": name,
        "boulders": len(y),
        "MAE": round(float(np.abs(pred - y).mean()), 3),
        "exact": round(float((rounded == y).mean()), 3),
    }


def evaluate(df: pd.DataFrame, folds: int = 5) -> pd.DataFrame:
    """Score every predictor (see the module documentation) on ``df``."""
    y = df["sub"].to_numpy()
    sectors = df["gym"] + "/" + df["zone"].astype(str)
    cv = GroupKFold(n_splits=folds)

    def cross_validated(x: pd.DataFrame):
        return cross_val_predict(Ridge(alpha=RIDGE_ALPHA), x, y, cv=cv, groups=sectors)

    levels = pd.get_dummies(df["level"]).astype(int)
    setter = df["initial_grade_score"] - (df["level"] - 3) * 5
    rows = [
        _scores("always 3", np.full(len(y), 3.0), y),
        _scores("mean per level", cross_validated(levels), y),
        _scores("styles + wall + gym", cross_validated(features(df)), y),
        _scores("setter's grade", setter, y),
    ]
    auto = df["auto_grade_score"].notna()
    if auto.any():
        sub = df[auto]
        rows += [
            _scores(
                "auto-grading (where suggested)",
                sub["auto_grade_score"] - (sub["level"] - 3) * 5,
                sub["sub"],
            ),
            _scores("setter's grade (same boulders)", setter[auto], sub["sub"]),
        ]
    return pd.DataFrame(rows)


def main() -> None:
    """Command-line entry point: print the scores as a Markdown table."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB, help="database file")
    args = parser.parse_args()
    df = load(db.connect(args.db))
    table = evaluate(df)
    print(f"Sub-grade within the level, {len(df)} boulders, CV grouped by sector\n")
    print("| " + " | ".join(table.columns) + " |")
    print("|" + "---|" * len(table.columns))
    for row in table.itertuples(index=False):
        print("| " + " | ".join(str(v) for v in row) + " |")


if __name__ == "__main__":
    main()
