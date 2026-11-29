# Roadmap & Porting Tracker

Tracks the clean-room port of FiftyOne capabilities onto the **DATA777 v2 (`Python + Lance + DuckDB + RustFS/S3 + WebGPU`)** architecture.

## Completed

1. **Lance + DuckDB Multimodal Core**:
   - Serverless `.lance` table storage on local disk or S3/RustFS (`s3://`).
   - Full-dataset snapshot versioning (`at_commit` time-travel & O(1) `restore()` Undo across tags, bounding boxes, and scalars).
   - Zero-Copy Apache Arrow query pipeline (`DuckDB` `list_filter` lambdas, seeded sampling, 12-bin histograms, and nested label class facets).
2. **FiftyOne-Style Python SDK & Importers**:
   - `Dataset`, `DatasetView`, `F()` expression builder, `launch_app()`, and remote `Client` / `View`.
   - `Dataset.from_coco`, `Dataset.from_yolo`, `Dataset.from_jsonl`, `Dataset.from_parquet`, `Dataset.from_dir`.
   - Zero-Copy S3 exporters (`Label Studio`, `COCO/CVAT`, `Ultralytics YOLO`, `Hugging Face`, `Parquet`, `JSONL`) and `StreamingDataset` for PyTorch.
3. **WebGPU Grid & FiftyOne Facet UX**:
   - PixiJS v8 WebGPU virtualized grid, glassmorphic `SampleModal`, and `CommitHistory`.
   - Interactive `FilterSidebar` with DuckDB sparkline histograms, categorical pills, per-field label toggles, and confidence threshold slider.
4. **Built-in Brain Operators (`⌘K`) & 2D Embeddings Space**:
   - `compute_visual_embeddings`, `compute_uniqueness`, `tag_near_duplicates`, `random_split`, and interactive 2D PCA `EmbeddingsPanel`.

## Next Planned Milestones

1. **Model Evaluation (`evaluate_detections` / `evaluate_classifications`)**:
   - Compute IoU matching (`TP` / `FP` / `FN` per object), precision-recall curves, mAP, and interactive confusion matrices in DuckDB/NumPy so users can click a confusion cell (`predicted: truck, gt: bus`) to filter error cases immediately.
2. **CLIP / SigLIP Text-to-Image Semantic Search**:
   - Optional Hugging Face `transformers` / `open_clip` operator enabling natural-language search (`"pedestrian in rain at night"`) directly over Lance vector indexes.
3. **Video & Multi-Sensor Grouped Sequences**:
   - Video keyframe extraction, timeline scrubber in `SampleModal`, and synchronized multi-camera `slice` views (`left_cam`, `front_cam`, `lidar_bev`).
4. **Thumbnail Atlas Batching & Background Lance Compaction**:
   - Multi-thumbnail sprite sheet packing and automatic background `ds.optimize.compact_files()` + `LabelList` / `IVF_PQ` index maintenance past 1M+ samples.
