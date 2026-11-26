"""Fetch a boulder's photo and grade from the Arkose+ app (plus.arkose.com).

.. rubric:: How it works

plus.arkose.com is a Meteor app. The data (boulders, gyms…) is not in the
page's HTML: it travels over a websocket, using Meteor's DDP protocol. This
script:

1. opens a websocket to the Meteor server (:data:`WS_URL`);
2. subscribes to two Meteor "publications": the gym info and the boulder;
3. receives the matching JSON documents (from Arkose's MongoDB database);
4. downloads the boulder photo, stored in a public Amazon S3 bucket;
5. writes ``<id>.jpg`` and ``<id>.json`` to the output directory.

.. rubric:: Arkose grading system

Arkose does not use Fontainebleau grades (6a, 7b…). It grades with **colour
levels**, each split into **5 sub-grades**, and maps each (level, sub-grade)
pair to a number of points. Example for Arkose Massy:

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
of the boulder's holds (see :attr:`Boulder.hold_color`).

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
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx
from websockets.sync.client import connect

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

    def _wait(self, predicate) -> dict:
        """Read server messages until ``predicate(msg)`` is true.

        Every message read along the way is handled:

        - ``ping``: answer ``pong``, otherwise the server closes the connection;
        - ``added`` / ``changed``: a document was added or updated, store it in
          ``self.collections``;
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
            elif kind == "nosub" and msg.get("error"):
                raise RuntimeError(f"Subscription refused: {msg['error']}")
            if predicate(msg):
                return msg

    def subscribe(self, name: str, *params) -> None:
        """Subscribe to publication ``name`` and wait for its initial data.

        The server first sends the documents (``added`` messages), then a
        ``ready`` message carrying our subscription id. At that point,
        ``self.collections`` holds everything the publication returns.

        Example: ``subscribe("_gyms.info", "arkose/massy")``.
        """
        self._next_id += 1
        sub_id = str(self._next_id)
        self._send({"msg": "sub", "id": sub_id, "name": name, "params": list(params)})
        self._wait(
            lambda m: (
                (m.get("msg") == "ready" and sub_id in m.get("subs", []))
                or (m.get("msg") == "nosub" and m.get("id") == sub_id)
            )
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

    level: int
    """Difficulty level, as a number (``label``).

    Ranges from 3 (easiest) to 8 (hardest) at Massy. This is the main part
    of the grade. E.g. ``8``.
    """

    level_name: str
    """Name of the colour that stands for this level (translation of ``level``).

    Read from the gym's ``labels`` field: 3 → ``"jaune"``, 4 → ``"vert"``,
    5 → ``"bleu"``, 6 → ``"rouge"``, 7 → ``"noir"``, 8 → ``"violet"``.
    ``"?"`` if the gym does not know the number. E.g. ``"violet"``.
    """

    sub_grade: str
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
    """Style codes of the boulder (``routeTypes``), e.g. ``[30, 28, 41, 2]``.

    They map to tags such as "Physique : Haut du corps"; the translation to
    text is not implemented yet.
    """

    picture_id: str
    """Id of the boulder photo on S3 (``picture.id``). E.g. ``"mB6TRfeuckfLfdbvx"``."""

    picture_url: str
    """Full-resolution photo URL, built from ``picture_id``."""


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


def fetch_boulder(boulder_id: str, gym_slug: str) -> Boulder:
    """Query the Arkose server and return the boulder with its decoded grade.

    Two subscriptions are needed:

    - ``_gyms.info`` gives the gym configuration, including the number →
      colour lookup tables (``labels``, ``holdsColors``);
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
        {},
    )

    level = b.get("label")
    pic_id = b["picture"]["id"]
    return Boulder(
        id=boulder_id,
        gym=gym_slug,
        zone=b.get("zone"),
        number=b.get("boulderNum"),
        level=level,
        # The gym's lookup tables are keyed by strings ("8"), hence str().
        level_name=gym.get("labels", {}).get(str(level), "?"),
        sub_grade=b.get("grade"),
        points=b.get("arbitraryPoints"),
        hold_color=gym.get("holdsColors", {}).get(str(b.get("holdsColor"))),
        route_types=b.get("routeTypes", []),
        picture_id=pic_id,
        picture_url=f"{S3_URL}/bouldersPics/{pic_id}.jpg",
    )


def download_picture(boulder: Boulder, out_dir: Path) -> Path:
    """Download the boulder photo to ``out_dir/<id>.jpg`` and return that path.

    Tries the full-resolution image first, then the 800 px-wide version if
    the former does not exist. Raises ``httpx.HTTPStatusError`` if neither is
    available.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{boulder.id}.jpg"
    with httpx.Client(timeout=30) as client:
        r = client.get(boulder.picture_url)
        if r.status_code != 200:
            r = client.get(f"{S3_URL}/800/bouldersPics/{boulder.picture_id}.jpg")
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
    print(f"Photo : {img}\nMétadonnées : {meta}")


# Runs only when the file is executed directly
# (python -m climbing.arkose …), not when it is imported.
if __name__ == "__main__":
    main()
