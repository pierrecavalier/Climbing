from climbing.arkose_scrapper import route_type_names

# Excerpt of the Arkose style catalog (gym "routeTypes", identical in every gym), 2026-11-26.
CATALOG = [
    [30, ["Tenue de prise de main", True, False, False, False, "", False, [28, 13]]],
    [28, ["Arquée/Semi-arquée/Tendu", True, True, True, True, "", 30]],
    [13, ["Pince", True, True, True, True, "", 30]],
    [41, ["Physique", True, False, False, False, "", False, [2, 37, 38]]],
    [2, ["Haut du corps", True, True, True, True, "", 41]],
    [37, ["Bas du corps", True, True, True, True, "", 41]],
    [38, ["Gainage", True, True, True, True, "", 41]],
    [31, ["Souplesse", True, True, True, True]],
    [100, ["Mystère", False, False, False, False]],
]


def test_example_boulder():
    # Boulder YGfdwnp7WHNhNGKQp, displayed by the app as
    # "#Tenue de prise de main : Arquée/Semi-arquée/Tendu #Physique : Haut du corps".
    assert route_type_names([30, 28, 41, 2], CATALOG) == [
        "Tenue de prise de main : Arquée/Semi-arquée/Tendu",
        "Physique : Haut du corps",
    ]


def test_several_sub_styles_of_one_category():
    assert route_type_names([41, 2, 38], CATALOG) == [
        "Physique : Haut du corps",
        "Physique : Gainage",
    ]


def test_sub_style_without_its_category_code():
    assert route_type_names([13], CATALOG) == ["Tenue de prise de main : Pince"]


def test_category_alone_and_top_level_style():
    assert route_type_names([41, 31], CATALOG) == ["Physique", "Souplesse"]


def test_follows_catalog_order_not_input_order():
    assert route_type_names([31, 2], CATALOG) == [
        "Physique : Haut du corps",
        "Souplesse",
    ]


def test_unknown_code_is_kept():
    assert route_type_names([2, 999], CATALOG) == [
        "Physique : Haut du corps",
        "#999",
    ]


def test_empty_inputs():
    assert route_type_names([], CATALOG) == []
    assert route_type_names([2], []) == ["#2"]
