"""Talk to the Arkose+ server (plus.arkose.com): connection and queries.

plus.arkose.com is a Meteor app. The data (gyms, boulders…) is not in the
page's HTML: it travels over a websocket, using Meteor's DDP protocol.
:class:`DDPClient` opens that websocket and subscribes to Meteor
"publications", which send JSON documents from Arkose's MongoDB database.

Publications used (found by inspecting the app; Arkose does not document
them and they may change without notice):

- ``_gyms.info(slug)``: a gym's configuration; ``"arkose"`` returns every
  Arkose gym at once (:func:`fetch_gyms`);
- ``_boulders.list(query, sort, limit, …)``: the **open** boulders of a gym
  (:func:`fetch_open_boulders`);
- ``_boulders.boulder(id)``: one boulder, open or closed
  (:func:`fetch_boulders_by_id`).

Decoding the documents is the job of :mod:`climbing.arkose.boulder`; this
module only fetches them.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

#: Websocket endpoint of the Meteor server (``wss`` = websocket over TLS).
WS_URL = "wss://plus.arkose.com/websocket"

#: Errors that mean "Arkose could not be reached or refused a request".
NETWORK_ERRORS = (OSError, TimeoutError, RuntimeError, WebSocketException)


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


#: Sort order used by the Arkose+ app for its boulder list.
LIST_SORT = {"isClosed": 1, "createdAt": -1, "boulderNum": -1, "label": -1}


def select_gyms(gyms: list[dict]) -> list[dict]:
    """Keep the Arkose bouldering gyms among the documents of ``_gyms.info("arkose")``.

    A gym is kept if it is a direct child of ``arkose``, holds boulders
    (``appType == "boulders"``; rope gyms are ``"ropes"``), is not hidden or
    closed, and is not a contest.

    >>> select_gyms([
    ...     {"slug": "arkose/didot", "appType": "boulders", "parentGyms": ["arkose"]},
    ...     {"slug": "arkose/issy", "appType": "ropes", "parentGyms": ["arkose"]},
    ...     {"slug": "arkose/massy/2023", "appType": "boulders",
    ...      "parentGyms": ["arkose/massy"]},
    ... ])[0]["slug"]
    'arkose/didot'
    """
    kept = [
        g
        for g in gyms
        if g.get("appType") == "boulders"
        and g.get("parentGyms") == ["arkose"]
        and not g.get("hidden")
        and not g.get("closed")
        and not g.get("hasContest")
    ]
    return sorted(kept, key=lambda g: g["slug"])


def fetch_gyms() -> list[dict]:
    """Return the full configuration of every Arkose bouldering gym (one request)."""
    with DDPClient() as ddp:
        ddp.subscribe("_gyms.info", "arkose")
    return select_gyms(list(ddp.collections.get("gyms", {}).values()))


def fetch_open_boulders(
    gym_slug: str,
    expected: int | None = None,
    on_boulder: Callable[[], object] | None = None,
) -> dict[str, dict]:
    """Return ``{boulder_id: document}`` for all open boulders of a gym.

    ``expected`` (the gym's ``bouldersCounts``) sets the page size so that one
    request is enough; a margin covers boulders added in the meantime.
    ``on_boulder()`` is called for each boulder as it arrives (progress bars).
    """
    limit = max(200, (expected or 0) + 50)

    def added(collection: str) -> None:
        if collection == "boulders" and on_boulder is not None:
            on_boulder()

    with DDPClient() as ddp:
        ddp.subscribe(
            "_boulders.list",
            {"gym": gym_slug, "isClosed": None},
            LIST_SORT,
            limit,
            None,
            on_added=added,
        )
    return {
        bid: doc
        for bid, doc in ddp.collections.get("boulders", {}).items()
        if doc.get("gym") == gym_slug
    }


def fetch_boulders_by_id(
    ids: list[str],
    delay: float = 0.2,
    on_boulder: Callable[[], object] | None = None,
) -> dict[str, dict]:
    """Fetch boulders one by one by id, open or not, over a single connection.

    Used for boulders that left the open list (probably taken down) to get
    their final state. Ids that the server does not know are simply missing
    from the result. ``on_boulder()`` is called after each request.
    """
    with DDPClient() as ddp:
        for i, bid in enumerate(ids):
            if i:
                time.sleep(delay)
            ddp.subscribe("_boulders.boulder", bid)
            if on_boulder is not None:
                on_boulder()
    found = ddp.collections.get("boulders", {})
    return {bid: found[bid] for bid in ids if bid in found}
