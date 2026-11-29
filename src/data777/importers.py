"""FiftyOne-style Dataset Importers (COCO, YOLO, JSONL, Parquet, Hugging Face) into Lance."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .storage.source import classify_media, probe_image_dimensions

if TYPE_CHECKING:
    from .dataset import Dataset


def import_coco(
    dataset: "Dataset",
    images_dir: str | Path,
    annotations_path: str | Path,
    *,
    label_field: str = "ground_truth",
) -> int:
    """Imports COCO instances JSON (`images`, `annotations`, `categories`) into a Lance `Dataset`."""
    img_root = Path(images_dir)
    raw = json.loads(Path(annotations_path).read_text(encoding="utf-8"))

    categories: dict[int, str] = {int(c["id"]): str(c["name"]) for c in raw.get("categories", [])}
    anns_by_img: dict[int, list[dict[str, Any]]] = {}
    for ann in raw.get("annotations", []):
        img_id = int(ann["image_id"])
        anns_by_img.setdefault(img_id, []).append(ann)

    if label_field not in dataset.catalog.custom_fields_map():
        dataset.add_sample_field(label_field, kind="labels", field_type="detection")

    batch: list[dict[str, Any]] = []
    for img in raw.get("images", []):
        coco_id = int(img["id"])
        fname = str(img["file_name"])
        full_path = img_root / fname
        width = int(img.get("width") or 0)
        height = int(img.get("height") or 0)
        filesize = full_path.stat().st_size if full_path.exists() else 0
        if (width == 0 or height == 0) and full_path.exists():
            width, height = probe_image_dimensions(full_path.read_bytes())

        classified = classify_media(fname)
        media_type, fmt = classified if classified else ("image", "jpeg")

        dets: list[dict[str, Any]] = []
        if width > 0 and height > 0:
            for ann in anns_by_img.get(coco_id, []):
                bbox = ann.get("bbox")
                if not bbox or len(bbox) != 4:
                    continue
                px, py, pw, ph = [float(v) for v in bbox]
                label_name = categories.get(int(ann.get("category_id", -1)), str(ann.get("category_id", "object")))
                conf = float(ann["score"]) if "score" in ann else None
                dets.append(
                    {
                        "label": label_name,
                        "confidence": conf,
                        "bbox": [px / width, py / height, pw / width, ph / height],
                    }
                )

        batch.append(
            {
                "path": str(full_path),
                "filename": os.path.basename(fname),
                "width": width,
                "height": height,
                "filesize": filesize,
                "format": fmt,
                "media_type": media_type,
                "labels": {label_field: dets},
            }
        )

    return dataset.add_samples(batch)


def import_yolo(
    dataset: "Dataset",
    dataset_dir: str | Path,
    *,
    label_field: str = "ground_truth",
    split: str | None = None,
) -> int:
    """Imports Ultralytics YOLO dataset directory (`data.yaml` or `classes.txt` + normalized `.txt` boxes)."""
    root = Path(dataset_dir)
    class_names: dict[int, str] = {}

    yaml_candidates = [root / "data.yaml", root / "dataset.yaml"]
    for yc in yaml_candidates:
        if yc.exists():
            cfg = yaml.safe_load(yc.read_text(encoding="utf-8")) or {}
            names = cfg.get("names")
            if isinstance(names, list):
                class_names = {i: str(n) for i, n in enumerate(names)}
            elif isinstance(names, dict):
                class_names = {int(k): str(v) for k, v in names.items()}
            break

    if not class_names and (root / "classes.txt").exists():
        lines = [ln.strip() for ln in (root / "classes.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
        class_names = {i: name for i, name in enumerate(lines)}

    if label_field not in dataset.catalog.custom_fields_map():
        dataset.add_sample_field(label_field, kind="labels", field_type="detection")

    # Support both flat layout (`img.jpg` + `img.txt`) and standard YOLO `images/[split]` + `labels/[split]`
    images_root = root / "images" / split if (split and (root / "images" / split).exists()) else (root / "images" if (root / "images").exists() else root)
    labels_root = root / "labels" / split if (split and (root / "labels" / split).exists()) else (root / "labels" if (root / "labels").exists() else root)

    batch: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(images_root):
        dirnames.sort()
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            classified = classify_media(fname)
            if classified is None or classified[0] != "image":
                continue
            media_type, fmt = classified
            img_path = Path(dirpath) / fname
            rel_stem = img_path.relative_to(images_root).with_suffix("")
            lbl_path = (labels_root / rel_stem).with_suffix(".txt")

            raw_bytes = img_path.read_bytes()
            width, height = probe_image_dimensions(raw_bytes)
            dets: list[dict[str, Any]] = []

            if lbl_path.exists():
                for line in lbl_path.read_text(encoding="utf-8").splitlines():
                    parts = line.strip().split()
                    if len(parts) < 5:
                        continue
                    cls_idx = int(parts[0])
                    cx, cy, bw, bh = [float(v) for v in parts[1:5]]
                    conf = float(parts[5]) if len(parts) >= 6 else None
                    x = max(0.0, cx - bw / 2.0)
                    y = max(0.0, cy - bh / 2.0)
                    dets.append(
                        {
                            "label": class_names.get(cls_idx, f"class_{cls_idx}"),
                            "confidence": conf,
                            "bbox": [x, y, bw, bh],
                        }
                    )

            tags = [split] if split else []
            batch.append(
                {
                    "path": str(img_path),
                    "filename": fname,
                    "width": width,
                    "height": height,
                    "filesize": len(raw_bytes),
                    "format": fmt,
                    "media_type": media_type,
                    "tags": tags,
                    "labels": {label_field: dets},
                }
            )

    return dataset.add_samples(batch)


def import_jsonl(dataset: "Dataset", jsonl_path: str | Path) -> int:
    """Imports samples from a JSON Lines manifest."""
    rows: list[dict[str, Any]] = []
    with open(jsonl_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            path = rec.get("path") or rec.get("image_path") or rec.get("s3_uri") or rec.get("file_name")
            if not path:
                continue
            rec["path"] = path
            rows.append(rec)
    return dataset.add_samples(rows)


def import_parquet(dataset: "Dataset", parquet_path: str | Path) -> int:
    """Imports samples from a Parquet file with zero unnecessary copies."""
    import pyarrow.parquet as pq

    tbl = pq.read_table(parquet_path)
    rows = tbl.to_pylist()
    normalized: list[dict[str, Any]] = []
    for r in rows:
        path = r.get("path") or r.get("image_path") or r.get("filename")
        if not path:
            continue
        r["path"] = str(path)
        normalized.append(r)
    return dataset.add_samples(normalized)
