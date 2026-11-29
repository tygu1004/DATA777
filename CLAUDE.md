# CLAUDE.md — DATA777 Project Guide

## Project Overview

**DATA777** is an open-source (Apache-2.0) multimodal ML dataset curation and visualization platform that ports **FiftyOne's developer ergonomics** onto a **serverless, version-controlled Lance + DuckDB + RustFS/S3 lakehouse** and a **PixiJS v8 WebGPU** frontend.

### Core Design Commitments
1. **Every feature stays free**: Multi-user web collaboration, S3/RustFS native integration, bearer token auth, and dataset version control are built into the open-source core.
2. **Zero external DB daemons**: Datasets live directly as `.lance` directories on local disk or S3-compatible object storage (`s3://bucket/dataset.lance` on **RustFS** / AWS S3). No MongoDB, ClickHouse, Postgres, or Qdrant server is required to run locally or in team environments.
3. **No Python row loops on the hot path**: Python (`FastAPI` + `Pydantic`) handles routing, typed schemas, and ML ecosystem integration; scanning, filtering, histograms, and vector search execute in **Lance (Rust / DataFusion)** and **DuckDB (C++)** over **Zero-Copy Apache Arrow**.
4. **Zero media duplication**: Source images/videos remain untouched in local storage or RustFS/S3; exports and training loaders (`DatasetView.to_pytorch`, Label Studio S3 sync, Hugging Face streaming) exchange lightweight URI pointers.

---

## Repository Layout

- `pyproject.toml` / `uv.lock`: Unified Python package (`data777` CLI + FastAPI server + SDK).
- `src/data777/`:
  - `catalog/lance_store.py`: `LanceCatalog` — Arrow schema evolution (`add_columns`), partial `merge_insert` patches, DataFusion bulk tag updates, native `nearest` vector search, and `restore()` O(1) snapshot Undo / `at_commit` time-travel.
  - `catalog/duckdb_query.py`: `DuckDBQueryEngine` — Zero-Copy Arrow queries (`con.sql(...).to_arrow_table()`), nested `list_filter` (`elem_match`) predicates, seeded sampling, and 12-bin histogram/class facet aggregations.
  - `dataset.py` & `expressions.py`: FiftyOne-style in-process `Dataset`, `DatasetView`, `F()` expressions, and `launch_app()`.
  - `importers.py` & `export.py` & `torch.py`: COCO, YOLO, JSONL, Parquet, Label Studio S3, Hugging Face, and PyTorch streaming connectors.
  - `brain.py`: Built-in operators (`compute_visual_embeddings`, `compute_uniqueness`, `tag_near_duplicates`, `random_split`, `project_embeddings_2d`).
  - `server/app.py` & `cli.py`: FastAPI HTTP server (`/api/*`) and `data777` CLI.
- `web/`: React 19 + TypeScript + Tailwind v4 + PixiJS v8 (WebGPU) virtualized grid, `FilterSidebar` (histograms & label facets), `SampleModal`, `OperatorModal` (`⌘K`), `EmbeddingsPanel` (2D PCA), `ExportModal`, and `CommitHistory`.
- `tests/`: `pytest` unit and end-to-end integration tests.
- `docs/`: Architecture, API, SDK, media, plugins, and roadmap specifications.

---

## Common Commands

```bash
# Install / sync Python 3.12 environment
uv sync --python 3.12 --extra dev

# Build WebGPU frontend into src/data777/webdist
cd web && npm run build

# Run full pytest suite
.venv/bin/pytest -v

# Start server on port 8777
.venv/bin/data777 serve --data-dir ./devdata --port 8777
```
