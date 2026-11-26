"""Sphinx configuration for the Climbing documentation.

Build with::

    uv run sphinx-build -W -b html docs docs/_build/html

Full list of options: https://www.sphinx-doc.org/en/master/usage/configuration.html
"""

from importlib.metadata import version as package_version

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
]

exclude_patterns = ["_build"]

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
