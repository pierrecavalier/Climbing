"""Climbing: Arkose boulder data for grade prediction.

Three subpackages, each depending only on the ones before it:

- :mod:`climbing.arkose`: talk to the Arkose+ server and decode its data
  (no database);
- :mod:`climbing.database`: store everything in SQLite and keep it up to date;
- :mod:`climbing.analysis`: learn from the stored data.
"""
