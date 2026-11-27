"""Fetch a boulder's photo and grade from the Arkose+ app (plus.arkose.com).

.. rubric:: How it works

plus.arkose.com is a Meteor app. The data (boulders, gyms…) is not in the
page's HTML: it travels over a websocket, using Meteor's DDP protocol. This
script:

1. opens a websocket to the Meteor server (:data:`WS_URL`);
2. subscribes to two Meteor "publications": the gym info and the boulder;
3. receives the matching JSON documents (from Arkose's MongoDB database);
4. downloads the boulder photo, stored in a public Amazon S3 bucket;
5. writes ``<id>.jpg`` (or ``.webp``) and ``<id>.json`` to the output directory.

.. rubric:: Arkose grading system

Arkose does not use Fontainebleau grades (6a, 7b…). It grades with **colour
levels**, each split into **5 sub-grades**, and maps each (level, sub-grade)
pair to a number of points. The scale is the same in every Arkose gym:

=====  ======  =========================
level  colour  points (sub-grade 1 → 5)
=====  ======  =========================
3      jaune   20, 22, 25, 28, 30
4      vert    40, 45, 50, 55, 60
5      bleu    75, 90, 100, 110, 125
6      rouge   150, 175, 200, 225, 250
7      noir    300, 350, 400, 450, 500
8      violet  600, 700, 800, 900, 1000
=====  ======  =========================

(Colour names are kept in French, as returned by the API.)

The level colour is a difficulty label; it may differ from the actual colour
of the boulder's holds (see :attr:`Boulder.hold_color`). For instance, at
Arkose Chevaleret (a former Climb Up gym) level 3 ("jaune") is set with
orange holds.

.. rubric:: Route types (boulder styles)

Each boulder lists style codes in ``routeTypes``, e.g. ``[30, 28, 41, 2]``.
The gym's own ``routeTypes`` field is the catalog that gives them meaning: a
list of ``[code, info]`` pairs, where ``info`` is an array read by position.

=====  ==============================================  ==========
index  meaning                                         status
=====  ==============================================  ==========
0      label, e.g. ``"Pince"``                         confirmed
1      ``useful``: shown in the public style filter    confirmed
2–4    unknown booleans                                unknown
5      unknown string, always empty so far             unknown
6      parent category code, or ``false`` if none      confirmed
7      child codes (categories only)                   inferred
=====  ==============================================  ==========

"Confirmed" means the Arkose+ front-end code reads that index for that
purpose; indexes 2–5 are never read by code available to anonymous visitors.

Styles form a two-level tree. Categories (e.g. 30 "Tenue de prise de main",
41 "Physique") group sub-styles (e.g. 28 "Arquée/Semi-arquée/Tendu", 2 "Haut
du corps"); some styles (e.g. 31 "Souplesse") have no category. A boulder
usually lists both a category and its sub-style. :func:`route_type_names`
turns the codes into readable labels, like the app does.

.. rubric:: Wall profiles

Each gym also gives every sector a list of wall-profile codes
(``zoneProfiles``). Arkose does not say what they mean; the inferred meanings
live in :mod:`climbing.wall_profiles` and are documented on the
:doc:`wall_profiles` page.

.. rubric:: Usage

.. code-block:: sh

    uv run python -m climbing.arkose_scrapper "https://plus.arkose.com/massy?b=YGfdwnp7WHNhNGKQp"

.. warning::

    The publication names (``_gyms.info``, ``_boulders.boulder``) and field
    names were found by inspecting the app. Arkose does not document them and
    they may change without notice.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
from websockets.sync.client import connect

from climbing.wall_profiles import wall_profile_names

#: Websocket endpoint of the Meteor server (``wss`` = websocket over TLS).
WS_URL = "wss://plus.arkose.com/websocket"

#: Root of the public Amazon S3 bucket holding the photos.
S3_URL = "https://socialboulder.s3-eu-west-1.amazonaws.com"


class DDPClient:
    """Minimal, synchronous client for DDP (Meteor's protocol).

    It can connect, subscribe to publications and collect the documents it
    receives. It does not handle authentication or method calls.

    Attributes
    ----------
    collections : dict[str, dict[str, dict]]
        Local copy of the received documents, keyed by collection then by id:
        ``collections["boulders"]["YGfdwnp7…"] -> {fields…}``.

    Example
    -------
    >>> with DDPClient() as ddp:
    ...     ddp.subscribe("_boulders.boulder", "YGfdwnp7WHNhNGKQp")
    >>> ddp.collections["boulders"]["YGfdwnp7WHNhNGKQp"]["label"]
    8
    """

    def __init__(self, url: str = WS_URL, timeout: float = 20.0):
        """Open the websocket and perform the DDP handshake.

        ``timeout`` (seconds) applies to opening the connection and to waiting
        for each message.
        """
        self.ws = connect(url, open_timeout=timeout, legacy=True)
        self.timeout = timeout
        self.collections: dict[str, dict[str, dict]] = {}
        self._next_id = 0  # counter used to number our subscriptions
        # Mandatory first message: announce the protocol version.
        # The server answers {"msg": "connected", "session": "..."}.
        self._send({"msg": "connect", "version": "1", "support": ["1"]})
        self._wait(lambda m: m.get("msg") == "connected")

    def _send(self, msg: dict) -> None:
        """Serialise ``msg`` to JSON and send it over the websocket."""
        self.ws.send(json.dumps(msg))

    def _wait(self, predicate, on_added: Callable[[str], None] | None = None) -> dict:
        """Read server messages until ``predicate(msg)`` is true.

        Every message read along the way is handled:

        - ``ping``: answer ``pong``, otherwise the server closes the connection;
        - ``added`` / ``changed``: a document was added or updated, store it in
          ``self.collections`` (and call ``on_added(collection)`` for ``added``);
        - ``nosub`` with an error: the subscription was refused, raise.

        Returns the message that satisfied ``predicate``.
        """
        while True:
            msg = json.loads(self.ws.recv(timeout=self.timeout))
            kind = msg.get("msg")
            if kind == "ping":
                self._send({"msg": "pong", "id": msg.get("id")})
            elif kind in ("added", "changed"):
                docs = self.collections.setdefault(msg["collection"], {})
                docs.setdefault(msg["id"], {}).update(msg.get("fields", {}))
                if kind == "added" and on_added is not None:
                    on_added(msg["collection"])
            elif kind == "nosub" and msg.get("error"):
                raise RuntimeError(f"Subscription refused: {msg['error']}")
            if predicate(msg):
                return msg

    def subscribe(
        self, name: str, *params, on_added: Callable[[str], None] | None = None
    ) -> None:
        """Subscribe to publication ``name`` and wait for its initial data.

        The server first sends the documents (``added`` messages), then a
        ``ready`` message carrying our subscription id. At that point,
        ``self.collections`` holds everything the publication returns.

        ``on_added(collection)`` is called for each document as it arrives,
        e.g. to drive a progress bar.

        Example: ``subscribe("_gyms.info", "arkose/massy")``.
        """
        self._next_id += 1
        sub_id = str(self._next_id)
        self._send({"msg": "sub", "id": sub_id, "name": name, "params": list(params)})
        self._wait(
            lambda m: (
                (m.get("msg") == "ready" and sub_id in m.get("subs", []))
                or (m.get("msg") == "nosub" and m.get("id") == sub_id)
            ),
            on_added,
        )

    def close(self) -> None:
        """Close the websocket."""
        self.ws.close()

    # Allows "with DDPClient() as ddp: …": the connection is closed
    # automatically when the block exits, even on error.
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@dataclass
class Boulder:
    """A climbing boulder and its grade, as recorded by Arkose.

    In parentheses: the field name in the original Meteor document, and the
    value for the example boulder ``YGfdwnp7WHNhNGKQp``.
    """

    id: str
    """Unique boulder id (``_id``). E.g. ``"YGfdwnp7WHNhNGKQp"``."""

    gym: str
    """Gym id, of the form ``"arkose/<city>"``. E.g. ``"arkose/massy"``."""

    zone: int | None
    """Sector (wall area) number within the gym (``zone``). E.g. ``13``."""

    number: int | None
    """Boulder number shown in the app (``boulderNum``). E.g. ``13``."""

    level: int | None
    """Difficulty level, as a number (``label``).

    Ranges from 3 (easiest) to 8 (hardest). This is the main part
    of the grade. E.g. ``8``.
    """

    level_name: str
    """Name of the colour that stands for this level (translation of ``level``).

    Read from the gym's ``labels`` field: 3 → ``"jaune"``, 4 → ``"vert"``,
    5 → ``"bleu"``, 6 → ``"rouge"``, 7 → ``"noir"``, 8 → ``"violet"``.
    ``"?"`` if the gym does not know the number. E.g. ``"violet"``.
    """

    sub_grade: str | None
    """Sub-grade within the level, from ``"1"`` (easy) to ``"5"`` (hard) (``grade``).

    Stored as text by Arkose. E.g. ``"3"``, i.e. "violet 3/5".
    """

    points: int | None
    """Points awarded for sending the boulder (``arbitraryPoints``).

    Depends only on (``level``, ``sub_grade``) through the gym's
    ``gradesPoints`` table, so it is a numeric, monotonic version of the
    grade, handy as a regression target. E.g. ``800``.
    """

    hold_color: str | None
    """Actual colour of the boulder's holds (``holdsColor``, via ``holdsColors``).

    Useful to spot the boulder in the photo, which also shows holds from
    other boulders. E.g. ``"violettes"``.
    """

    route_types: list[int]
    """Raw style codes of the boulder (``routeTypes``). E.g. ``[30, 28, 41, 2]``.

    Mixes category codes (30, 41) and sub-style codes (28, 2). See
    :attr:`route_type_names` for the readable version.
    """

    route_type_names: list[str]
    """Readable styles, translated from :attr:`route_types` with the gym catalog.

    Built by :func:`route_type_names`. E.g. ``["Tenue de prise de main :
    Arquée/Semi-arquée/Tendu", "Physique : Haut du corps"]``.
    """

    wall_profiles: list[int]
    """Wall-profile codes of the boulder's sector (gym ``zoneProfiles[zone]``).

    E.g. ``[5]`` for a strongly overhanging sector, ``[4, 7]`` for an
    overhanging dièdre. Empty if the gym has no profile for this sector.
    """

    wall_profile_names: list[str]
    """Readable wall profiles, translated by
    :func:`~climbing.wall_profiles.wall_profile_names`.

    The meanings are **inferred**, not provided by Arkose: hypotheses end with
    ``" ?"`` and unknown codes appear as ``"#<code>"``. E.g. ``["fort dévers"]``.
    """

    picture_id: str | None
    """Id of the boulder photo on S3 (``picture.id``), ``None`` if the boulder has
    no photo. E.g. ``"mB6TRfeuckfLfdbvx"``."""

    picture_format: str
    """File extension of the photo: ``"webp"`` if ``picture.format`` says so,
    ``"jpg"`` otherwise (same rule as the Arkose+ app). E.g. ``"jpg"``."""

    picture_url: str | None
    """Full-resolution photo URL, built from ``picture_id`` and ``picture_format``
    (``None`` without photo)."""


def parse_url(url: str) -> tuple[str, str]:
    """Extract the gym and boulder id from an Arkose+ URL.

    >>> parse_url("https://plus.arkose.com/massy?b=YGfdwnp7WHNhNGKQp")
    ('arkose/massy', 'YGfdwnp7WHNhNGKQp')

    Raises ``ValueError`` if the URL does not have the expected shape.
    """
    # Group 1: the gym name in the path ("massy").
    # Group 2: the value of the b= parameter in the query string.
    m = re.search(r"plus\.arkose\.com/([\w-]+)\?(?:.*&)?b=(\w+)", url)
    if not m:
        raise ValueError(f"Unrecognised Arkose boulder URL: {url}")
    return f"arkose/{m.group(1)}", m.group(2)


def route_type_names(codes: list[int], catalog: list) -> list[str]:
    """Translate a boulder's style codes into readable labels.

    Parameters
    ----------
    codes
        The boulder's ``routeTypes``, e.g. ``[30, 28, 41, 2]``.
    catalog
        The gym's ``routeTypes``: a list of ``[code, info]`` pairs (see the
        module documentation for the layout of ``info``).

    Returns
    -------
    list[str]
        One label per style, in catalog order:

        - a sub-style is prefixed with its category: ``"Physique : Haut du corps"``;
        - a category is dropped when one of its sub-styles is also listed,
          since the sub-style label already names it;
        - a style without category keeps its own label: ``"Souplesse"``;
        - an unknown code is kept as ``"#<code>"`` so nothing is silently lost.

    Examples
    --------
    >>> catalog = [
    ...     [41, ["Physique", True, False, False, False, "", False, [2, 37]]],
    ...     [2, ["Haut du corps", True, True, True, True, "", 41]],
    ...     [37, ["Bas du corps", True, True, True, True, "", 41]],
    ...     [31, ["Souplesse", True, True, True, True]],
    ... ]
    >>> route_type_names([41, 2, 31], catalog)
    ['Physique : Haut du corps', 'Souplesse']
    >>> route_type_names([41, 99], catalog)
    ['Physique', '#99']
    """
    info_by_code = {code: info for code, info in catalog}

    def parent_of(info: list) -> int | None:
        # Index 6 holds the parent code, or False for top-level styles.
        return info[6] if len(info) > 6 and info[6] is not False else None

    selected = set(codes)
    # Categories that are already named through one of their selected children.
    named_by_child = {
        parent_of(info_by_code[c]) for c in selected if c in info_by_code
    } - {None}

    names = []
    # Follow the catalog order (as the app does), then append unknown codes.
    for code, info in catalog:
        if code not in selected or code in named_by_child:
            continue
        parent = parent_of(info)
        if parent is not None and parent in info_by_code:
            names.append(f"{info_by_code[parent][0]} : {info[0]}")
        else:
            names.append(info[0])
    names += [f"#{c}" for c in codes if c not in info_by_code]
    return names


def fetch_boulder(boulder_id: str, gym_slug: str) -> Boulder:
    """Query the Arkose server and return the boulder with its decoded grade.

    Two subscriptions are needed:

    - ``_gyms.info`` gives the gym configuration, including the number →
      colour lookup tables (``labels``, ``holdsColors``), the style catalog
      (``routeTypes``) and the wall profile of each sector (``zoneProfiles``);
    - ``_boulders.boulder`` gives the boulder document itself.

    Raises ``LookupError`` if the boulder does not exist (any more).
    """
    with DDPClient() as ddp:
        ddp.subscribe("_gyms.info", gym_slug)
        ddp.subscribe("_boulders.boulder", boulder_id)

    b = ddp.collections.get("boulders", {}).get(boulder_id)
    if b is None:
        raise LookupError(f"Boulder {boulder_id} not found")
    # The publication may return several gyms (e.g. attached contests):
    # keep the one whose slug matches exactly.
    gym = next(
        (
            g
            for g in ddp.collections.get("gyms", {}).values()
            if g.get("slug") == gym_slug
        ),
        {"slug": gym_slug},
    )
    return boulder_from_docs(boulder_id, b, gym)


def picture_format(doc: dict) -> str:
    """Photo file extension of a boulder document: ``"webp"`` or ``"jpg"``.

    Newer photos are stored as WebP; the Arkose+ app picks the extension
    from ``picture.format`` the same way.
    """
    return "webp" if (doc.get("picture") or {}).get("format") == "webp" else "jpg"


def boulder_from_docs(boulder_id: str, b: dict, gym: dict) -> Boulder:
    """Build a :class:`Boulder` from raw Meteor documents.

    Parameters
    ----------
    boulder_id
        The boulder's ``_id`` (DDP sends it beside the fields, not inside).
    b
        The boulder document's fields.
    gym
        The gym document (from ``_gyms.info``), used to decode numbers into
        colours, style labels and wall profiles.
    """
    level = b.get("label")
    codes = b.get("routeTypes") or []
    profiles = gym.get("zoneProfiles", {}).get(str(b.get("zone")), [])
    pic_id = (b.get("picture") or {}).get("id")
    ext = picture_format(b)
    return Boulder(
        id=boulder_id,
        gym=gym.get("slug", b.get("gym", "")),
        zone=b.get("zone"),
        number=b.get("boulderNum"),
        level=level,
        # The gym's lookup tables are keyed by strings ("8"), hence str().
        level_name=gym.get("labels", {}).get(str(level), "?"),
        sub_grade=b.get("grade"),
        points=b.get("arbitraryPoints"),
        hold_color=gym.get("holdsColors", {}).get(str(b.get("holdsColor"))),
        route_types=codes,
        route_type_names=route_type_names(codes, gym.get("routeTypes", [])),
        wall_profiles=profiles,
        wall_profile_names=wall_profile_names(profiles),
        picture_id=pic_id,
        picture_format=ext,
        picture_url=f"{S3_URL}/bouldersPics/{pic_id}.{ext}" if pic_id else None,
    )


def download_picture(boulder: Boulder, out_dir: Path) -> Path:
    """Download the boulder photo to ``out_dir/<id>.<jpg|webp>`` and return that path.

    Tries the full-resolution image first, then the 800 px-wide version if
    the former does not exist. Raises ``httpx.HTTPStatusError`` if neither is
    available.
    """
    if not boulder.picture_url:
        raise LookupError(f"Boulder {boulder.id} has no photo")
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = boulder.picture_format
    path = out_dir / f"{boulder.id}.{ext}"
    with httpx.Client(timeout=30) as client:
        r = client.get(boulder.picture_url)
        if r.status_code != 200:
            r = client.get(f"{S3_URL}/800/bouldersPics/{boulder.picture_id}.{ext}")
        r.raise_for_status()
    path.write_bytes(r.content)
    return path


def main() -> None:
    """Command-line entry point: one boulder URL → photo + JSON."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Download an Arkose boulder's photo and grade"
    )
    parser.add_argument(
        "url", help="e.g. https://plus.arkose.com/massy?b=YGfdwnp7WHNhNGKQp"
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data/raw"),
        help="output directory (default: data/raw)",
    )
    args = parser.parse_args()

    gym_slug, boulder_id = parse_url(args.url)
    boulder = fetch_boulder(boulder_id, gym_slug)
    img = download_picture(boulder, args.out)
    meta = args.out / f"{boulder.id}.json"
    meta.write_text(
        json.dumps(asdict(boulder), indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print(f"Niveau {boulder.level_name} {boulder.sub_grade}/5 ({boulder.points} pts)")
    if boulder.route_type_names:
        print("Style : " + " · ".join(boulder.route_type_names))
    if boulder.wall_profile_names:
        print("Mur (déduit) : " + " · ".join(boulder.wall_profile_names))
    print(f"Photo : {img}\nMétadonnées : {meta}")


# Runs only when the file is executed directly
# (python -m climbing.arkose_scrapper …), not when it is imported.
if __name__ == "__main__":
    main()
