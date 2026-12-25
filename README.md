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
(SQLite), with the URLs of their photos.

## Download the photos

```sh
uv run climbing-photos
```

Saves every boulder photo at full resolution to `data/photos/` (one file per
distinct image, ~2 GB) and records it in the `photos` table. Not included in
the database backups.

## Leave boulders out

```sh
uv run climbing-exclude "https://plus.arkose.com/tours?b=ID" --reason "marked with tape"
uv run climbing-exclude --list
```

Excluded boulders (e.g. marked with tape instead of coloured holds) stay in
the database but leave `training_set`.

## Weekly update

```sh
uv run climbing-update
```

Adds new boulders, closes taken-down ones with their final values, updates the
rest, downloads the photos of new boulders and writes a report to `logs/`. Backs up the database to `data/backups/`
first. Scheduled every Monday with the Windows Task Scheduler.

## Cut photos into objects and label them

```sh
uv run climbing-segments   # SAM 2.1 on every photo (~4 h on a GPU)
uv run climbing-label      # local page to label objects: hold, volume, wall...
uv run climbing-objects --train && uv run climbing-objects   # classify them
```

## Example notebooks

- `examples/query_database.ipynb`: SQL query examples on the database.
- `examples/grade_model_without_photos.ipynb`: trains grade models without photos, saves the
  best one to `data/models/` and predicts the grade of provisionally graded
  boulders.
- `examples/grade_model_photos.ipynb`: the same evaluation from the photos,
  using a pretrained vision model (DINOv2) on views of each boulder. Needs
  the photos and the `vision` dependency group (PyTorch, installed by
  `uv sync`); uses the GPU if there is one.
- `examples/grade_model_photos_1_to_30.ipynb`: predicts the whole grade (1 to 30)
  from the photos, with the boulder shown without its hold colour, which
  gives the level away.
- `examples/sub_grade_cnn.ipynb`: trains a convolutional network on the
  boulders themselves to predict the sub-grade. Needs a GPU (about 40 minutes).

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
