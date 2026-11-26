from climbing.arkose_scrapper import WALL_PROFILES, wall_profile_names


def test_angle_scale_is_ordered_from_slab_to_steep():
    assert [WALL_PROFILES[c][0] for c in range(1, 6)] == [
        "dalle",
        "vertical",
        "léger dévers",
        "dévers",
        "fort dévers",
    ]


def test_angle_plus_shape():
    assert wall_profile_names([4, 7]) == ["dévers", "dièdre"]


def test_likely_code_has_no_question_mark():
    assert wall_profile_names([8, 9]) == ["arête", "sortie en rétablissement"]


def test_hypothesis_is_flagged_and_unknown_is_kept():
    assert wall_profile_names([2, 13, 6]) == ["vertical", "toit ?", "#6"]


def test_empty():
    assert wall_profile_names([]) == []


def test_confidence_values_are_known():
    assert {conf for _, conf in WALL_PROFILES.values()} <= {
        "strong",
        "likely",
        "hypothesis",
    }
