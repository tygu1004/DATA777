"""Zero-Copy dataset exporters (COCO, YOLO, Label Studio S3, Hugging Face, Parquet, JSONL)."""

from __future__ import annotations

import json
import os
from typing import Any, Protocol

from .models import Detection, FieldDef, Sample


class SampleSourceView(Protocol):
    def samples(self) -> Any: ...
    def schema(self) -> list[FieldDef]: ...


def _as_detection(val: Any) -> Detection | None:
    if isinstance(val, Detection):
        return val
    if isinstance(val, dict) and "label" in val and "bbox" in val:
        return Detection.model_validate(val)
    return None


def _default_label_field(view: SampleSourceView) -> str:
    for field in view.schema():
        if field.kind == "labels" and field.type == "detection":
            return field.name
    raise ValueError("no detection-type labels field found; pass label_field explicitly")


def export_coco(view: SampleSourceView, path: str, label_field: str | None = None, storage_prefix: str = "") -> None:
    field = label_field or _default_label_field(view)
    prefix = storage_prefix.rstrip("/")
    categories: dict[str, int] = {}
    images = []
    annotations = []
    ann_id = 1

    for sample in view.samples():
        img_entry: dict[str, Any] = {
            "id": sample.id,
            "file_name": sample.filename,
            "width": sample.width,
            "height": sample.height,
        }
        if prefix:
            img_entry["s3_url"] = f"{prefix}/{sample.path.lstrip('/')}"
        images.append(img_entry)

        for raw_val in sample.labels.get(field, []):
            det = _as_detection(raw_val)
            if det is None:
                continue
            if det.label not in categories:
                categories[det.label] = len(categories) + 1
            x, y, w, h = det.bbox
            annotations.append(
                {
                    "id": ann_id,
                    "image_id": sample.id,
                    "category_id": categories[det.label],
                    "bbox": [x * sample.width, y * sample.height, w * sample.width, h * sample.height],
                    "area": (w * sample.width) * (h * sample.height),
                    "iscrowd": 0,
                }
            )
            ann_id += 1

    coco = {
        "images": images,
        "annotations": annotations,
        "categories": [{"id": i, "name": name} for name, i in categories.items()],
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(coco, f, indent=2)


def export_label_studio(
    view: SampleSourceView,
    path: str,
    label_field: str | None = None,
    storage_prefix: str = "",
) -> None:
    tasks = []
    field = label_field
    prefix = storage_prefix.rstrip("/")

    for sample in view.samples():
        results = []
        if sample.tags:
            results.append(
                {
                    "from_name": "tag",
                    "to_name": "image",
                    "type": "choices",
                    "value": {"choices": sample.tags},
                }
            )
        if field and field in sample.labels:
            for i, raw_val in enumerate(sample.labels[field]):
                det = _as_detection(raw_val)
                if det is None:
                    continue
                x, y, w, h = det.bbox
                results.append(
                    {
                        "id": f"result_{sample.id}_{i}",
                        "from_name": "label",
                        "to_name": "image",
                        "type": "rectanglelabels",
                        "original_width": sample.width,
                        "original_height": sample.height,
                        "image_rotation": 0,
                        "value": {
                            "rotation": 0,
                            "x": x * 100,
                            "y": y * 100,
                            "width": w * 100,
                            "height": h * 100,
                            "rectanglelabels": [det.label],
                        },
                    }
                )

        image_uri = f"{prefix}/{sample.path.lstrip('/')}" if prefix else sample.path
        tasks.append(
            {
                "id": sample.id,
                "data": {
                    "image": image_uri,
                    "filename": sample.filename,
                    "width": sample.width,
                    "height": sample.height,
                    "filesize": sample.filesize,
                    "format": sample.format,
                },
                "annotations": [{"result": results}] if results else [],
            }
        )

    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(tasks, f, indent=2)


def export_huggingface(
    view: SampleSourceView,
    path: str,
    label_field: str | None = None,
    storage_prefix: str = "",
) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    field = label_field
    prefix = storage_prefix.rstrip("/")

    with open(path, "w", encoding="utf-8") as f:
        for sample in view.samples():
            image_uri = f"{prefix}/{sample.path.lstrip('/')}" if prefix else sample.path
            record: dict[str, Any] = {
                "file_name": sample.filename,
                "image_path": image_uri,
                "width": sample.width,
                "height": sample.height,
                "tags": sample.tags,
            }
            if field and field in sample.labels:
                bboxes = []
                categories = []
                for raw_val in sample.labels[field]:
                    det = _as_detection(raw_val)
                    if det is not None:
                        bboxes.append(
                            [
                                det.bbox[0] * sample.width,
                                det.bbox[1] * sample.height,
                                det.bbox[2] * sample.width,
                                det.bbox[3] * sample.height,
                            ]
                        )
                        categories.append(det.label)
                record["objects"] = {"bbox": bboxes, "category": categories}
            f.write(json.dumps(record) + "\n")


def to_hf_dataset(view: SampleSourceView, label_field: str | None = None) -> Any:
    try:
        from datasets import Dataset  # type: ignore[import-untyped]
    except ImportError as e:
        raise ImportError('Hugging Face datasets conversion needs datasets: pip install "data777[hf]"') from e

    records = []
    for sample in view.samples():
        rec: dict[str, Any] = {
            "image": sample.path,
            "filename": sample.filename,
            "width": sample.width,
            "height": sample.height,
            "tags": sample.tags,
        }
        if label_field and label_field in sample.labels:
            dets = [_as_detection(v) for v in sample.labels[label_field]]
            valid = [d for d in dets if d is not None]
            rec["objects"] = {
                "bbox": [d.bbox for d in valid],
                "category": [d.label for d in valid],
            }
        records.append(rec)
    return Dataset.from_list(records)


def export_yolo(
    view: SampleSourceView, path: str, label_field: str | None = None, storage_prefix: str = ""
) -> None:
    field = label_field or _default_label_field(view)
    os.makedirs(path, exist_ok=True)

    categories: dict[str, int] = {}
    samples: list[Sample] = list(view.samples())
    for sample in samples:
        for raw_val in sample.labels.get(field, []):
            det = _as_detection(raw_val)
            if det is not None and det.label not in categories:
                categories[det.label] = len(categories)

    with open(os.path.join(path, "classes.txt"), "w", encoding="utf-8") as f:
        for name in categories:
            f.write(name + "\n")

    for sample in samples:
        stem, _ = os.path.splitext(sample.filename)
        lines = []
        for raw_val in sample.labels.get(field, []):
            det = _as_detection(raw_val)
            if det is None:
                continue
            x, y, w, h = det.bbox
            cx, cy = x + w / 2, y + h / 2
            lines.append(f"{categories[det.label]} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}")
        with open(os.path.join(path, f"{stem}.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))


def export_jsonl(
    view: SampleSourceView, path: str, label_field: str | None = None, storage_prefix: str = ""
) -> None:
    prefix = storage_prefix.rstrip("/")
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for sample in view.samples():
            d = sample.model_dump()
            if prefix:
                d["s3_uri"] = f"{prefix}/{sample.path.lstrip('/')}"
            f.write(json.dumps(d) + "\n")


def export_parquet(
    view: SampleSourceView, path: str, label_field: str | None = None, storage_prefix: str = ""
) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    prefix = storage_prefix.rstrip("/")
    ids, paths, filenames, widths, heights, tags_col, labels_col = [], [], [], [], [], [], []
    for sample in view.samples():
        ids.append(sample.id)
        paths.append(f"{prefix}/{sample.path.lstrip('/')}" if prefix else sample.path)
        filenames.append(sample.filename)
        widths.append(sample.width)
        heights.append(sample.height)
        tags_col.append(sample.tags)
        if label_field:
            values = sample.labels.get(label_field, [])
            labels_col.append(json.dumps([v.model_dump() if hasattr(v, "model_dump") else v for v in values]))
        else:
            labels_col.append(None)

    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    table = pa.table(
        {
            "id": ids,
            "path": paths,
            "filename": filenames,
            "width": widths,
            "height": heights,
            "tags": tags_col,
            "labels": labels_col,
        }
    )
    pq.write_table(table, path)
