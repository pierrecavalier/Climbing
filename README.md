# Climbing
Looking to assess the grade of a given boulder in a gym

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync                      # create .venv and install dependencies
uv run pytest                # run tests
uv run ruff check .          # lint
```

## Pull all boulders

```sh
uv run climbing-pull
```

Stores every open boulder of every Arkose bouldering gym in `data/climbing.db`
(SQLite). Photos are not downloaded, only their URLs.

## Weekly update

```sh
uv run climbing-update
```

Adds new boulders, closes taken-down ones with their final values, updates the
rest and writes a report to `logs/`. Backs up the database to `data/backups/`
first. Scheduled every Monday with the Windows Task Scheduler.

## Example notebooks

- `examples/query_database.ipynb`: SQL query examples on the database.
- `examples/grade_model_without_photos.ipynb`: trains grade models without photos, saves the
  best one to `data/models/` and predicts the grade of provisionally graded
  boulders.

Open them in VS Code (kernel: `.venv`). Outputs are stripped automatically on commit (nbstripout git filter; after a fresh clone run `uv run nbstripout --install` once).

## Fetch a single boulder

```sh
uv run climbing-boulder "https://plus.arkose.com/massy?b=YGfdwnp7WHNhNGKQp"
```

Writes the photo and its grade (`<id>.jpg`, `<id>.json`) to `data/raw/`.
Data is for personal use only (see Arkose+ terms) and is not committed.

## Documentation

Built with [Sphinx](https://www.sphinx-doc.org/) (sources in `docs/`):

```sh
uv run sphinx-build -W -b html docs docs/_build/html
```

Then open `docs/_build/html/index.html`.
