from climbing.arkose.wall_profiles import (
    CONFIDENCE_LEVELS,
    WALL_PROFILES,
    rst_table,
    wall_profile_names,
)


def test_angle_scale_is_ordered_from_slab_to_steep():
    assert [WALL_PROFILES[c].label for c in range(1, 6)] == [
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
    assert wall_profile_names([2, 6, 16]) == ["vertical", "gros dévers ?", "#16"]


def test_empty():
    assert wall_profile_names([]) == []


def test_every_profile_is_documented():
    for profile in WALL_PROFILES.values():
        assert profile.confidence in CONFIDENCE_LEVELS
        assert profile.label and profile.evidence


def test_rst_table_without_data_lists_every_code():
    table = rst_table()
    assert table.startswith(".. list-table::")
    for code, profile in WALL_PROFILES.items():
        assert f"* - {code}\n" in table
        assert profile.evidence in table
    assert "gyms (/" not in table


def test_rst_table_with_data_adds_counts_and_unknown_codes():
    table = rst_table({3: (29, 220), 16: (1, 1)}, n_gyms=29, n_sectors=678)
    assert "gyms (/29)" in table
    assert "220 (32 %)" in table
    assert "* - 16\n     - unknown" in table
    assert "1 (<1 %)" in table
