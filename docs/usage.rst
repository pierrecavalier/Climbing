Usage
=====

Setup
-----

The project is managed with `uv <https://docs.astral.sh/uv/>`_:

.. code-block:: sh

   uv sync                # create .venv and install dependencies
   uv run pytest          # run the tests
   uv run ruff check .    # lint

Pull all boulders into the database
-----------------------------------

.. code-block:: sh

   uv run climbing-pull                       # every Arkose bouldering gym
   uv run climbing-pull --gym arkose/didot    # a single gym

This stores every open boulder in ``data/climbing.db`` (see :mod:`climbing.database.db`
for the tables). Photos are not downloaded, only their URLs. Run it again
later (e.g. weekly) to add new boulders and record how grades and send counts
evolve.

Query it from Python:

.. code-block:: python

   import sqlite3, pandas as pd

   conn = sqlite3.connect("data/climbing.db")
   df = pd.read_sql("SELECT * FROM boulders_full", conn)

   # Boulders with a confirmed grade and a photo, ready for learning
   # (final = 1: taken down, grade frozen). See climbing.database.db.
   train = pd.read_sql("SELECT * FROM training_set", conn)

How often each (pseudonymous) setter's grade was revised up or down, comparing
the confirmed grade with the setter's initial grade:

.. code-block:: sql

   SELECT s.setter,
          COUNT(*)                                    AS boulders,
          AVG(b.level > b.initial_level OR
              (b.level = b.initial_level AND b.sub_grade > b.initial_sub_grade))
                                                      AS share_graded_up,
          AVG(b.level < b.initial_level OR
              (b.level = b.initial_level AND b.sub_grade < b.initial_sub_grade))
                                                      AS share_graded_down
   FROM boulder_setters s JOIN boulders b ON b.id = s.boulder_id
   WHERE s.role = 'setter' AND b.temp_grade = 0
   GROUP BY s.setter HAVING boulders >= 20
   ORDER BY share_graded_down DESC;

Setters are pseudonyms (see :mod:`climbing.database.db`): keep per-setter results
private.

Weekly update
-------------

.. code-block:: sh

   uv run climbing-update

Adds new boulders, closes and freezes the ones taken down (with their final
values, fetched by id), updates the others, and writes a Markdown report to
``logs/<date>_<time>.md``: boulders added and closed, grade revisions,
unexpected changes, a watch list and errors. The database is backed up to
``data/backups/`` first (one copy per week is kept). A Windows notification
appears when the report needs a look. See :mod:`climbing.database.update`.

It is meant to run every Monday through the Windows Task Scheduler, with
"run as soon as possible after a missed start", so it runs at the next logon
if the computer was off.

Baseline: grades without photos
-------------------------------

.. code-block:: sh

   uv run climbing-baseline

Prints how well the sub-grade within a level can be predicted without photos
(constant, styles and wall profile, setter's grade, auto-grading): the scores a
photo model has to beat. See :mod:`climbing.analysis.baseline`.

Example notebooks
-----------------

The ``examples/`` folder holds Jupyter notebooks:

- ``query_database.ipynb`` walks through SQL queries on the database, from
  counting boulders to JSON fields, history and pseudonymous setters;
- ``grade_model_without_photos.ipynb`` trains models that predict the confirmed sub-grade
  without photos (the scores of :mod:`climbing.analysis.baseline`, and a model
  that also uses the setter's grade and auto-grading), saves the best one to
  ``data/models/`` and predicts the grade of boulders still graded
  provisionally.

Open them in VS Code and pick the ``.venv`` kernel, or run:

.. code-block:: sh

   uv run --with jupyterlab jupyter lab examples/

Outputs contain Arkose data, so they are **stripped automatically on commit**
by `nbstripout <https://github.com/kynan/nbstripout>`_ (a git filter): you keep
them in your working copy, git only stores the clean notebook. After a fresh
clone, enable the filter once with ``uv run nbstripout --install``.

Fetch a single boulder
----------------------

.. code-block:: sh

   uv run climbing-boulder "https://plus.arkose.com/massy?b=YGfdwnp7WHNhNGKQp"

This writes two files to ``data/raw/``:

- ``<id>.jpg`` or ``<id>.webp``: the full-resolution photo of the wall;
- ``<id>.json``: the boulder's metadata and grade (see
  :class:`climbing.arkose.boulder.Boulder`).

.. note::

   Arkose's terms of use allow personal, non-commercial use only, and the gym
   photos belong to Arkose. ``data/`` is git-ignored: do not publish it.

Build this documentation
------------------------

.. code-block:: sh

   uv run sphinx-build -W -b html docs docs/_build/html

Then open ``docs/_build/html/index.html``. ``-W`` turns warnings into errors,
so broken references or badly formatted docstrings fail the build.

Generated files
---------------

None of these are committed (they are listed in ``.gitignore``):

.. list-table::
   :header-rows: 1
   :widths: 30 30 40

   * - path
     - written by
     - content
   * - ``data/climbing.db``
     - ``climbing-pull``
     - SQLite database: gyms, sectors, style catalog, boulders and their
       history (see :mod:`climbing.database.db`). Personal data is stripped.
   * - ``data/.setter_key``
     - ``climbing-pull`` (first run)
     - secret key behind the setter pseudonyms. Keep it private; deleting it
       makes the next pull assign new, unrelated pseudonyms
   * - ``data/backups/climbing-<date>.db``
     - ``climbing-update``
     - copy of the database taken before each update (the 2 newest and one
       per week for 8 weeks are kept)
   * - ``data/models/sub_grade_at_opening.joblib``
     - ``examples/grade_model_without_photos.ipynb``
     - trained grade model and its input columns (load with ``joblib.load``)
   * - ``logs/<date>_<time>.md``
     - ``climbing-update``
     - report of one update: added, closed, grade revisions, anomalies
   * - ``data/raw/<id>.jpg`` / ``.webp``
     - ``climbing-boulder``
     - full-resolution photo of one boulder's wall
   * - ``data/raw/<id>.json``
     - ``climbing-boulder``
     - that boulder's metadata (:class:`~climbing.arkose.boulder.Boulder`)
   * - ``docs/_generated/wall_profiles_table.rst``
     - ``sphinx-build`` (via ``docs/conf.py``)
     - the :doc:`api/arkose/wall_profiles` table, rendered from
       :data:`~climbing.arkose.wall_profiles.WALL_PROFILES` and the database
   * - ``docs/_build/html/``
     - ``sphinx-build``
     - this documentation as a website
