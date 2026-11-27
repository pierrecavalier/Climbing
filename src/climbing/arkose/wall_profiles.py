"""Inferred meaning of the Arkose wall-profile codes.

Each gym has a ``zoneProfiles`` field mapping a sector number to a list of
wall-profile codes, e.g. ``{"11": [3, 7]}``. Unlike boulder styles, **Arkose
provides no translation for these codes**: the app never displays them (they
are probably used server-side, e.g. by the coach). The meanings in
:data:`WALL_PROFILES` were **inferred** in November 2026 from three sources:

- the share of style tags per code: from code 1 to 5, "Placement/Sensation"
  falls from 51 % to 4 % and "Haut du corps" rises from 14 % to 61 %;
- photos of sectors that carry a code;
- review of those photos by a climber who knows the gyms.

:data:`WALL_PROFILES` is the single source of truth: the scraper, the database
and the documentation table (:func:`rst_table`) all read it.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Allowed confidence levels, from most to least certain.
CONFIDENCE_LEVELS = ("strong", "likely", "hypothesis")


@dataclass(frozen=True)
class WallProfile:
    """Meaning of one wall-profile code."""

    label: str
    """Short label in French, as used in the gyms. E.g. ``"dièdre"``."""

    confidence: str
    """How sure we are: ``"strong"``, ``"likely"`` or ``"hypothesis"``."""

    evidence: str
    """Why we think so (photos, style statistics, climber's review…)."""


#: Inferred meaning of the gym ``zoneProfiles`` codes. Codes missing here are
#: unknown. Codes 1–5 give the wall angle; the others describe a shape or
#: feature that comes on top of an angle (``[4, 7]`` = overhanging dièdre).
WALL_PROFILES: dict[int, WallProfile] = {
    1: WallProfile("dalle", "strong", "style gradient; photos"),
    2: WallProfile("vertical", "strong", "style gradient"),
    3: WallProfile("léger dévers", "strong", "style gradient"),
    4: WallProfile("dévers", "strong", "style gradient"),
    5: WallProfile(
        "fort dévers", "strong", "style gradient; photos all taken from below"
    ),
    6: WallProfile(
        "gros dévers",
        "hypothesis",
        "only on overhanging walls (Toulouse 8, Nice 12–13, Tours Nord 16–17); "
        'climber: Toulouse 8 is "just a big overhang" with a continuous slope',
    ),
    7: WallProfile("dièdre", "strong", "photos of inside corners in several gyms"),
    8: WallProfile("arête", "likely", "photos of outside corners"),
    9: WallProfile(
        "sortie en rétablissement",
        "likely",
        "walls topped by a mantle band; confirmed by climber. "
        "Massy 18 ``[9, 1]`` is probably a data error",
    ),
    10: WallProfile(
        "traversée", "strong", "named by climber (Montreuil 20–21, Sèvres 20–21)"
    ),
    11: WallProfile(
        "toit",
        "strong",
        "named by climber: a roof is present (Pantin 20, Sèvres 21, "
        "Strasbourg Saint-Denis 10, Toulouse 4–5)",
    ),
    12: WallProfile(
        "angle très ouvert / pilier",
        "likely",
        "pillars (Pantin 22–23, Sèvres 5, Didot 11); "
        'climber: a sharp angle, "like 180°"',
    ),
    13: WallProfile(
        "rupture horizontale",
        "hypothesis",
        "Bordeaux 1–2, Chevaleret 12 and 19; climber: horizontal breaks "
        "(but roofs, which have one too, are coded 11)",
    ),
    14: WallProfile("psychobloc", "strong", "Genevois 16–17, named by climber"),
    15: WallProfile(
        "angle aigu",
        "likely",
        "climber: the two faces meet at a bit less than 90°",
    ),
    39: WallProfile(
        "sortie en rétablissement",
        "likely",
        "Genevois 12 only; climber: mantles. Probably a typo for code 9",
    ),
}


def wall_profile_names(codes: list[int]) -> list[str]:
    """Translate wall-profile codes with :data:`WALL_PROFILES`.

    Codes whose meaning is only a hypothesis get a ``" ?"`` suffix, and
    unknown codes are kept as ``"#<code>"`` so nothing is silently lost.

    >>> wall_profile_names([4, 7])
    ['dévers', 'dièdre']
    >>> wall_profile_names([2, 6, 16])
    ['vertical', 'gros dévers ?', '#16']
    """
    names = []
    for code in codes:
        profile = WALL_PROFILES.get(code)
        if profile is None:
            names.append(f"#{code}")
        elif profile.confidence == "hypothesis":
            names.append(f"{profile.label} ?")
        else:
            names.append(profile.label)
    return names


def rst_table(
    distribution: dict[int, tuple[int, int]] | None = None,
    n_gyms: int | None = None,
    n_sectors: int | None = None,
) -> str:
    """Render :data:`WALL_PROFILES` as a reStructuredText ``list-table``.

    Parameters
    ----------
    distribution
        Optional ``code -> (gyms, sectors)`` counts, e.g. from
        :func:`climbing.database.db.wall_profile_distribution`. When given, the table
        gets "gyms" and "sectors" columns, and codes seen in the data but
        missing from :data:`WALL_PROFILES` are listed as unknown.
    n_gyms, n_sectors
        Totals, used for the column headers and the sector percentages.
    """
    codes = sorted(set(WALL_PROFILES) | set(distribution or {}))
    header = ["code", "meaning", "confidence"]
    if distribution is not None:
        header += [f"gyms (/{n_gyms})", "sectors (% of all)"]
    header.append("evidence")

    rows = []
    for code in codes:
        profile = WALL_PROFILES.get(code)
        if profile:
            label = profile.label + (" ?" if profile.confidence == "hypothesis" else "")
            row = [str(code), label, profile.confidence]
        else:
            row = [str(code), "unknown", "—"]
        if distribution is not None:
            gyms, sectors = distribution.get(code, (0, 0))
            pct = 100 * sectors / n_sectors if n_sectors else 0
            share = f"{pct:.0f} %" if pct >= 1 else "<1 %"
            row += [str(gyms), f"{sectors} ({share})"]
        row.append(profile.evidence if profile else "not seen on a photo yet")
        rows.append(row)

    widths = "6 22 10 8 14 40" if distribution is not None else "6 22 10 50"
    lines = [".. list-table::", "   :header-rows: 1", f"   :widths: {widths}", ""]
    for row in [header, *rows]:
        lines.append(f"   * - {row[0]}")
        lines += [f"     - {cell}" for cell in row[1:]]
    return "\n".join(lines) + "\n"
