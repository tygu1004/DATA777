# data777 Architecture (v2: Lance + DuckDB + Python + WebGPU)

This document records the architectural decisions behind **data777 v2**: an open-source
multimodal ML dataset visualization and curation platform that brings **FiftyOne-style
ergonomics** onto a **zero-daemon, version-controlled Lance + DuckDB + RustFS/S3 lakehouse**
and a **PixiJS WebGPU** frontend.

## Core Principles

1. **Every feature stays free (Apache-2.0).** Multi-user collaboration, cloud object storage
   (`s3://` / RustFS), token authentication, and dataset version control are built into the
   open-source core rather than gated behind an enterprise tier.
2. **Zero external database daemons required.** Unlike FiftyOne (which spawns and requires
   MongoDB) or split multi-DB stacks, a dataset is simply a `.lance` directory on local disk
   or directly on **RustFS / S3** (`s3://bucket/dataset.lance`).
3. **10M–1B scale via descriptor interfaces & Rust/C++ native engines.** Python serves only
   as the API/SDK & ML ecosystem layer (`FastAPI` + `Pydantic`); all scanning, filtering,
   vector search, and aggregations execute inside **Lance (Rust / DataFusion)** and **DuckDB
   (C++ vectorized OLAP)** communicating via **Zero-Copy Apache Arrow** with the GIL released.
4. **Zero media duplication.** Original images and videos stay in place on local storage or
   RustFS/S3; data777 stores lightweight URI pointers, typed annotations, embeddings, and
   versioned manifests.

---

## Architecture Layers

| Layer | Engine | Why it was chosen |
|---|---|---|
| **Multimodal Table & Versioning** | **Lance (`pylance`, Rust)** | O(1) random row lookup for grid scrolling, native MVCC manifest snapshots (`version=N` & instant O(1) `restore()` Undo across tags, labels, scalars, and embeddings), zero-rewrite sub-column addition (`add_columns` / partial `merge_insert`), built-in Roaring Bitmap scalar indexes, and disk-based ANN vector search. |
| **Analytical Queries & Facets** | **DuckDB (`duckdb`, C++)** | Scans `LanceDataset` via Zero-Copy Apache Arrow with projection & predicate pushdown. Computes nested `UNNEST` label filters (`elem_match`), histograms, and class counts across millions of rows in tens of milliseconds. |
| **API Server & Python SDK** | **Python (`FastAPI` + `Pydantic`)** | Single unified codebase for both in-process notebook usage (`import data777 as d7; d7.launch_app(ds)`) and remote team servers (`data777 serve`). Direct compatibility with PyTorch, Hugging Face `datasets`, CLIP/SigLIP, and FiftyOne-inspired `F()` expressions. |
| **Object Storage** | **Local FS / S3 (`RustFS`)** | Pure S3-compatible streaming (`s3://`) with path-style addressing for self-hosted Apache-2.0 **RustFS** as well as AWS S3 / R2 / GCS. |
| **Frontend Grid & Inspector** | **React 19 + PixiJS v8 (WebGPU)** | GPU-accelerated virtualized grid (`TanStack Virtual` + bounded LRU texture cache), glassmorphic `SampleModal`, `CommitHistory`, and Zero-Copy `ExportModal`. |

---

## Version Control & Undo

Every curation mutation (`set` bulk tag operations, `patch` label/scalar edits) creates an
immutable **Lance manifest version** paired with human-readable commit metadata:

- **Point-in-time reproducibility (`at_commit`)**: Training scripts pin a `View` or `DatasetView`
  to `at_commit=N`, which opens `lance.dataset(uri, version=v)` without blocking concurrent
  curation on `HEAD`.
- **Full-dataset O(1) Undo**: `POST /api/undo` (or `dataset.undo()`) invokes Lance's manifest
  `restore()` against the commit's `before_lance_version`, reverting tags, bounding boxes, or
  scalars in milliseconds without rewriting data files.
- **What is not versioned**: Source media files at `path` are treated as immutable read-only
  blobs (pair with object bucket versioning or lakeFS if blob-level history is required).

---

## FiftyOne Clean-Room Port Strategy

Rather than inventing UX and SDK abstractions from scratch or inheriting FiftyOne's MongoDB
bottlenecks, data777 ports FiftyOne's proven ergonomics onto Lance + DuckDB:

- **Data model**: `Sample` with dynamic `scalar`, `tags`, `labels` (`Classification`,
  `Detection`, `Keypoints`), and fixed-dimension `embedding` fields.
- **Fluent Python View API**: `dataset.match(F("width") >= 1280).match_tags("val").filter_labels("predictions", F("confidence") > 0.7).sort_by_similarity("clip", query)`.
- **Faceted Sidebar & Aggregations**: `/api/facets` computes numeric histograms and nested
  label class counts in one vectorized DuckDB pass.
