"""Tests for FiftyOne-style Importers (COCO, YOLO) and Brain Operators (Embeddings, Uniqueness, Near-Duplicates, 2D Map)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from data777 import Dataset, F
from data777.server import create_app


def test_coco_and_yolo_importers(tmp_path: Path) -> None:
    # 1. Prepare raw images + COCO JSON
    coco_imgs = tmp_path / "coco_imgs"
    coco_imgs.mkdir()
    Image.new("RGB", (1000, 800), color=(200, 30, 30)).save(coco_imgs / "img1.jpg")
    Image.new("RGB", (500, 500), color=(30, 200, 30)).save(coco_imgs / "img2.jpg")

    coco_json = tmp_path / "instances.json"
    coco_json.write_text(
        json.dumps(
            {
                "images": [
                    {"id": 10, "file_name": "img1.jpg", "width": 1000, "height": 800},
                    {"id": 20, "file_name": "img2.jpg", "width": 500, "height": 500},
                ],
                "categories": [{"id": 1, "name": "dog"}, {"id": 2, "name": "bicycle"}],
                "annotations": [
                    {"id": 1, "image_id": 10, "category_id": 1, "bbox": [100, 160, 400, 320], "score": 0.91},
                    {"id": 2, "image_id": 20, "category_id": 2, "bbox": [50, 50, 250, 250], "score": 0.77},
                ],
            }
        ),
        encoding="utf-8",
    )

    ds_coco = Dataset.from_coco(coco_imgs, coco_json, data_dir=tmp_path / "lance_coco")
    assert ds_coco.count() == 2
    dogs = ds_coco.filter_labels("ground_truth", F("label") == "dog")
    assert dogs.count() == 1
    det = dogs.first().labels["ground_truth"][0]  # type: ignore[union-attr]
    assert det.label == "dog"
    assert abs(det.bbox[0] - 0.1) < 1e-4 and abs(det.bbox[1] - 0.2) < 1e-4

    # 2. Export to YOLO and re-import via Dataset.from_yolo!
    yolo_dir = tmp_path / "yolo_export"
    ds_coco.export("yolo", str(yolo_dir), label_field="ground_truth")
    # Copy images alongside for flat YOLO import
    Image.new("RGB", (1000, 800), color=(200, 30, 30)).save(yolo_dir / "img1.jpg")
    Image.new("RGB", (500, 500), color=(30, 200, 30)).save(yolo_dir / "img2.jpg")

    ds_yolo = Dataset.from_yolo(yolo_dir, data_dir=tmp_path / "lance_yolo")
    assert ds_yolo.count() == 2
    assert ds_yolo.filter_labels("ground_truth", F("label") == "bicycle").count() == 1


def test_brain_operators_and_api_endpoints(tmp_path: Path) -> None:
    imgs = tmp_path / "imgs"
    imgs.mkdir()
    # Two identical red images (near duplicates!) and one distinct blue image
    Image.new("RGB", (256, 256), color=(240, 20, 20)).save(imgs / "dup_a.jpg")
    Image.new("RGB", (256, 256), color=(240, 20, 20)).save(imgs / "dup_b.jpg")
    Image.new("RGB", (256, 256), color=(20, 60, 240)).save(imgs / "unique_blue.jpg")

    app = create_app(data_dir=tmp_path / "server_data")
    with TestClient(app) as client:
        # Index images
        j_idx = client.post("/api/index", json={"path": str(imgs)}).json()["job_id"]
        assert client.get(f"/api/jobs/{j_idx}?wait=5").json()["status"] == "succeeded"

        # Check /api/operators list
        ops = client.get("/api/operators").json()["items"]
        assert {o["id"] for o in ops} >= {
            "compute_visual_embeddings",
            "compute_uniqueness",
            "tag_near_duplicates",
            "random_split",
        }

        # 1. Run compute_visual_embeddings operator
        j_emb = client.post("/api/operators/compute_visual_embeddings", json={"field": "visual_emb"}).json()["job_id"]
        emb_job = client.get(f"/api/jobs/{j_emb}?wait=5").json()
        assert emb_job["status"] == "succeeded"
        assert emb_job["result"]["embedded"] == 3

        # 2. Fetch 2D embedding map
        map_pts = client.get("/api/embeddings/visual_emb/map").json()["items"]
        assert len(map_pts) == 3
        assert all(0.0 <= p["x"] <= 1.0 and 0.0 <= p["y"] <= 1.0 for p in map_pts)

        # 3. Run compute_uniqueness operator -> blue image should have highest uniqueness!
        j_uniq = client.post("/api/operators/compute_uniqueness", json={"embedding_field": "visual_emb"}).json()["job_id"]
        assert client.get(f"/api/jobs/{j_uniq}?wait=5").json()["status"] == "succeeded"

        samples = client.get("/api/samples").json()["items"]
        by_name = {s["filename"]: s for s in samples}
        assert by_name["unique_blue.jpg"]["scalars"]["uniqueness"] > by_name["dup_a.jpg"]["scalars"]["uniqueness"]

        # 4. Run tag_near_duplicates -> exactly 1 duplicate copy (dup_b.jpg) tagged!
        j_dup = client.post(
            "/api/operators/tag_near_duplicates",
            json={"embedding_field": "visual_emb", "threshold": 0.99, "tag": "near_duplicate"},
        ).json()["job_id"]
        dup_res = client.get(f"/api/jobs/{j_dup}?wait=5").json()["result"]
        assert dup_res["duplicates_found"] == 1
