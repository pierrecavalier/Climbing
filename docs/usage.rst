Usage
=====

Setup
-----

The project is managed with `uv <https://docs.astral.sh/uv/>`_:

.. code-block:: sh

   uv sync                # create .venv and install dependencies
   uv run pytest          # run the tests
   uv run ruff check .    # lint

Fetch a boulder
---------------

.. code-block:: sh

   uv run python -m climbing.arkose_scrapper "https://plus.arkose.com/massy?b=YGfdwnp7WHNhNGKQp"

This writes two files to ``data/raw/``:

- ``<id>.jpg`` or ``<id>.webp``: the full-resolution photo of the wall;
- ``<id>.json``: the boulder's metadata and grade (see
  :class:`climbing.arkose_scrapper.Boulder`).

.. note::

   Arkose's terms of use allow personal, non-commercial use only, and the gym
   photos belong to Arkose. ``data/`` is git-ignored: do not publish it.

Build this documentation
------------------------

.. code-block:: sh

   uv run sphinx-build -W -b html docs docs/_build/html

Then open ``docs/_build/html/index.html``. ``-W`` turns warnings into errors,
so broken references or badly formatted docstrings fail the build.
