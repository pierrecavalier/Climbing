"""Baseline scores on a synthetic training set (no Arkose data needed)."""

import json

import numpy as np
import pandas as pd

from climbing.analysis import baseline
from climbing.database import db


def synthetic(n=200, seed=0):
    """Boulders whose sub-grade is fixed by one style: a learnable signal."""
    rng = np.random.default_rng(seed)
    level = rng.integers(3, 9, n)
    crimpy = rng.integers(0, 2, n)
    sub = np.where(crimpy == 1, 5, 1)
    return pd.DataFrame(
        {
            "gym": rng.choice(["arkose/a", "arkose/b"], n),
            "zone": rng.integers(1, 11, n),
            "level": level,
            "grade_score": (level - 3) * 5 + sub,
            "initial_grade_score": (level - 3) * 5 + 3,
            "auto_grade_score": [
                (lv - 3) * 5 + s if i % 10 == 0 else None
                for i, (lv, s) in enumerate(zip(level, sub, strict=True))
            ],
            "route_type_names": [
                json.dumps(["Réglettes"] if c else ["Plats"]) for c in crimpy
            ],
            "wall_profiles": json.dumps([4]),
            "sub": sub,
        }
    )


def test_features_are_zero_one_columns():
    x = baseline.features(synthetic(20))
    assert {"style: Réglettes", "style: Plats", "wall: 4", "level_3"} <= set(x)
    assert set(np.unique(x.to_numpy())) <= {0, 1}


def test_evaluate_finds_the_signal():
    table = baseline.evaluate(synthetic()).set_index("predictor")
    assert table.loc["always 3", "MAE"] == 2.0
    assert table.loc["setter's grade", "exact"] == 0.0
    assert table.loc["styles + wall + gym", "MAE"] < 0.5
    assert table.loc["auto-grading (where suggested)", "exact"] == 1.0
    assert table.loc["auto-grading (where suggested)", "boulders"] == 20


def test_load_adds_the_sub_grade():
    conn = db.connect(":memory:")
    gym = {"slug": "arkose/t", "name": "T", "labels": {"6": "rouge"}, "zones": {}}
    db.upsert_gym(conn, gym, "t")
    doc = {
        "gym": "arkose/t",
        "zone": 1,
        "label": 6,
        "grade": "4",
        "initialLabel": 6,
        "initialGrade": "4",
        "tempGrade": False,
        "picture": {"id": "p"},
    }
    db.upsert_boulder(conn, "b", doc, gym, "t")
    assert baseline.load(conn)["sub"].tolist() == [4]
