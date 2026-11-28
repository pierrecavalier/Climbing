API reference
=============

The ``climbing`` package has three subpackages; each one only depends on the
ones before it.

Arkose: talk to the server and decode its data
----------------------------------------------

.. toctree::
   :maxdepth: 1

   api/arkose/client
   api/arkose/boulder
   api/arkose/wall_profiles

Database: store everything and keep it up to date
-------------------------------------------------

.. toctree::
   :maxdepth: 1

   api/database/db
   api/database/pull
   api/database/photos
   api/database/exclude
   api/database/update

Analysis: learn from the data
-----------------------------

.. toctree::
   :maxdepth: 1

   api/analysis/baseline
   api/analysis/vision
   api/analysis/segments
   api/analysis/labelling
   api/analysis/objects
