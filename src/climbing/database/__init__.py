"""Store Arkose data in SQLite and keep it up to date.

- :mod:`~climbing.database.db`: schema, migrations, upserts and views;
- :mod:`~climbing.database.pull`: full pull of every gym;
- :mod:`~climbing.database.photos`: photo files in ``data/photos/``;
- :mod:`~climbing.database.exclude`: boulders left out of the training set by
  hand;
- :mod:`~climbing.database.update`: weekly update with a report.
"""
