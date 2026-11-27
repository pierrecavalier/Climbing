climbing.arkose.wall_profiles
=============================

Every Arkose gym gives each sector a list of wall-profile codes
(``zoneProfiles``), e.g. ``[4, 7]``. Arkose does not publish what they mean.
The meanings below are **inferred**: see :mod:`climbing.arkose.wall_profiles` for how.

The table is generated from :data:`climbing.arkose.wall_profiles.WALL_PROFILES` when
the documentation is built, so it never drifts from the code. If a local
database (``data/climbing.db``) exists, the "gyms" and "sectors" columns count
where each code is used, and codes found in the data but not yet decoded show
up as *unknown*. A sector can carry several codes, so the percentages do not
add up to 100 %. Hypotheses are marked with "?".

.. include:: ../../_generated/wall_profiles_table.rst

Global angle codes, local shape codes
-------------------------------------

Codes 1–5 describe the **wall angle** and are applied consistently: each is
used in (nearly) every gym. The other codes describe a **shape or feature**
(dièdre, arête, roof, pillar…) and are not: apart from 7 (dièdre) and 8
(arête), each is used by only a few gyms, and each gym uses its own small
subset of them. For example, roofs are coded 11 in several gyms, but the roof
of Chevaleret 19 is coded 13.

The likely explanation (a climber's theory, consistent with the data): sector
profiles are entered once when a gym opens, by whoever sets it up, and are
rarely revisited. So:

- **codes 1–5 are reliable** and comparable across gyms: use them as the main
  wall feature;
- **shape codes are a noisy hint**: a code means the feature is there, but its
  absence does not mean the feature is absent.

API
---

.. automodule:: climbing.arkose.wall_profiles
