"""Sphinx configuration for the Climbing documentation.

Build with::

    uv run sphinx-build -W -b html docs docs/_build/html

Full list of options: https://www.sphinx-doc.org/en/master/usage/configuration.html
"""

from importlib.metadata import version as package_version
from pathlib import Path

# -- Project information -----------------------------------------------------

project = "Climbing"
author = "Pierre Cavalier"
copyright = f"2026, {author}"
release = package_version("climbing")
version = release

# -- General configuration ---------------------------------------------------

extensions = [
    "sphinx.ext.autodoc",  # pull documentation from docstrings
    "sphinx.ext.napoleon",  # understand NumPy-style docstrings
    "sphinx.ext.intersphinx",  # link to other projects' docs (Python, httpx…)
    "sphinx.ext.viewcode",  # add "[source]" links to highlighted source code
    "sphinxcontrib.mermaid",  # diagrams (database schema)
]

exclude_patterns = ["_build", "_generated"]

# Mermaid diagrams: mouse wheel zooms, drag pans; taller box for the schema.
mermaid_d3_zoom = True
mermaid_height = "700px"

# -- Generated content -------------------------------------------------------
# The wall-profile table (from climbing.arkose.wall_profiles.WALL_PROFILES) and the
# database diagram (from climbing.database.db.SCHEMA) are rendered
# at every build; the table gets usage counts from the local database if any.

DOCS_DIR = Path(__file__).parent
GENERATED_DIR = DOCS_DIR / "_generated"
DB_PATH = DOCS_DIR.parent / "data" / "climbing.database.db"


def _write_wall_profiles_table() -> None:
    from climbing.arkose.wall_profiles import rst_table

    distribution = n_gyms = n_sectors = None
    if DB_PATH.exists():
        from climbing.database.db import connect, wall_profile_distribution

        conn = connect(DB_PATH)
        try:
            distribution, n_gyms, n_sectors = wall_profile_distribution(conn)
        finally:
            conn.close()
    GENERATED_DIR.mkdir(exist_ok=True)
    (GENERATED_DIR / "wall_profiles_table.rst").write_text(
        rst_table(distribution, n_gyms, n_sectors), encoding="utf-8"
    )


def _write_db_schema() -> None:
    """Database diagram, generated from the SQL schema itself."""
    from climbing.database.db import connect, mermaid_er, rst_tables

    conn = connect(":memory:")
    try:
        GENERATED_DIR.mkdir(exist_ok=True)
        (GENERATED_DIR / "db_schema.mmd").write_text(mermaid_er(conn), encoding="utf-8")
        (GENERATED_DIR / "db_tables.rst").write_text(rst_tables(conn), encoding="utf-8")
    finally:
        conn.close()


_write_wall_profiles_table()
_write_db_schema()

# -- autodoc / napoleon ------------------------------------------------------

autodoc_member_order = "bysource"  # keep the order used in the source file
autodoc_typehints = "description"  # show type hints in the parameter list
autodoc_default_options = {"members": True}
autoclass_content = "both"  # class docstring + __init__ docstring

napoleon_google_docstring = False
napoleon_numpy_docstring = True

# -- intersphinx -------------------------------------------------------------

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
}

# -- HTML output -------------------------------------------------------------

html_theme = "furo"
html_title = f"Climbing {release}"
