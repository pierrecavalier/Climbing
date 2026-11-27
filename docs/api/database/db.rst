climbing.database.db
====================

Relational schema
-----------------

Generated from the SQL schema (:data:`climbing.database.db.SCHEMA`) at every build, so
it always matches the code. Solid lines are declared foreign keys; dotted
lines are relations through a composite key (``gym`` + ``zone``, ``gym`` +
``code``) that SQLite does not enforce. The ``boulders_full`` view joins
``boulders`` with ``zones``.

.. mermaid:: ../../_generated/db_schema.mmd

Scroll to zoom, drag to move, or use the ⛶ button for full screen. The same
schema as text (selectable, and easier to read on a small screen):

.. include:: ../../_generated/db_tables.rst

Module
------

.. automodule:: climbing.database.db
