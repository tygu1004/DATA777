# DATA777

**Open-source multimodal ML dataset visualization & curation — FiftyOne ergonomics powered by Lance, DuckDB, RustFS/S3, and WebGPU.**

- **Zero Database Daemons**: Powered by [Lance](https://lancedb.github.io/lance/) (Rust) and [DuckDB](https://duckdb.org/) (C++) over Zero-Copy Apache Arrow. Runs on a local folder or directly on S3-compatible object storage ([RustFS](https://rustfs.com/), AWS S3, R2) with no MongoDB required.
- **Git-like Dataset Versioning & O(1) Undo**: Every tag batch, bounding box patch, or uniqueness score is tracked against immutable Lance manifest snapshots (`at_commit` reproducible views and instant `Undo`).
- **WebGPU Virtualized Grid & Facet Explorer**: Smooth browsing with PixiJS v8 WebGPU, live DuckDB sparkline histograms, confidence sliders, `⌘K` Brain operators, and interactive 2D PCA embeddings space.
- **3D LiDAR & Multi-Sensor Rerun Cockpit**: Native multi-sensor `group_id` + `slice` navigation, Bird's-Eye-View (BEV) LiDAR radar thumbnails, `Cuboid3D` annotations, and an embedded dark-mode [Rerun](https://rerun.io/) WebGPU 3D + synchronized multi-camera timeline inspector.
- **Zero-Copy Exports & PyTorch Streaming**: Stream curated slices directly from RustFS/S3 into Label Studio, CVAT/COCO, Ultralytics YOLO, Hugging Face `datasets`, or PyTorch `DataLoader` without duplicating media files.

---

## Quick Start

### 1. Install & Build

```bash
uv sync --python 3.12 --extra dev
cd web && npm install && npm run build && cd ..
```

### 2. Launch Server

```bash
.venv/bin/data777 serve --data-dir ./devdata --port 8777
```

Open `http://localhost:8777` in your browser. Press `⌘K` (or `Ctrl+K`) to run built-in Brain operators (`Compute Visual Embeddings`, `Compute Uniqueness Score`, `Detect & Tag Near-Duplicates`, `Create Train/Val/Test Split`).

### 3. Python SDK (FiftyOne-style API)

```python
import data777 as d7
from data777 import F

# Import from folder, COCO, YOLO, Parquet, or JSONL
ds = d7.Dataset.from_coco("./images", "./instances.json", data_dir="./my_data")

# Compute visual embeddings & uniqueness scores
ds.compute_visual_embeddings()
ds.compute_uniqueness()

# Fluent filtering over scalars, tags, and nested detections
view = (
    ds.match(F("width") >= 1280)
    .filter_labels("ground_truth", (F("label") == "car") & (F("confidence") >= 0.8))
)

# Launch interactive WebGPU app directly from Python / Jupyter
session = d7.launch_app(view, port=8777)
```

---

## Testing

```bash
.venv/bin/pytest -v
```

## License

Apache-2.0
