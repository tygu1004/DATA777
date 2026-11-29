"""End-to-end FastAPI server, indexing, thumbnails, tokens, jobs, and Zero-Copy export tests."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from data777 import Dataset
from data777.server import create_app


def _make_sample_images(img_dir: Path) -> None:
    img_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 480), color=(220, 40, 40)).save(img_dir / "red.jpg")
    Image.new("RGB", (1920, 1080), color=(40, 180, 90)).save(img_dir / "green.png")
    Image.new("RGBA", (800, 600), color=(40, 80, 220, 180)).save(img_dir / "blue.png")


def _wait_job(client: TestClient, job_id: str) -> dict:
    resp = client.get(f"/api/jobs/{job_id}?wait=5")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "succeeded", data
    return data


def test_fastapi_e2e_index_commit_undo_thumbs_and_facets(tmp_path: Path) -> None:
    img_dir = tmp_path / "raw_images"
    _make_sample_images(img_dir)

    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        # 1. Schema endpoint
        schema_resp = client.get("/api/schema")
        assert schema_resp.status_code == 200
        field_names = {f["name"] for f in schema_resp.json()["fields"]}
        assert {"id", "path", "width", "height", "tags"}.issubset(field_names)

        # 2. Index folder via async job
        idx_resp = client.post("/api/index", json={"path": str(img_dir)})
        assert idx_resp.status_code == 202
        idx_job = _wait_job(client, idx_resp.json()["job_id"])
        assert idx_job["result"]["indexed"] == 3

        # 3. Verify count, samples, thumbnails, and facets
        assert client.get("/api/samples/count").json()["count"] == 3
        samples = client.get("/api/samples").json()["items"]
        assert len(samples) == 3

        thumb_resp = client.get(f"/api/thumbnails/{samples[0]['id']}")
        assert thumb_resp.status_code == 200
        assert thumb_resp.headers["content-type"] == "image/jpeg"

        facets_resp = client.get("/api/facets")
        assert facets_resp.status_code == 200
        assert any(f["field"] == "width" for f in facets_resp.json()["items"])

        # 4. Tag commit -> check /api/tags -> Undo -> check empty
        c_resp = client.post(
            "/api/commits",
            json={
                "message": "tagcurated",
                "kind": "set",
                "field": "tags",
                "selection": {"mode": "explicit", "ids": [1, 2]},
                "op": "add",
                "value": "curated",
            },
        )
        assert c_resp.status_code == 202
        _wait_job(client, c_resp.json()["job_id"])

        tags = client.get("/api/tags").json()["items"]
        assert tags == [{"tag": "curated", "count": 2}]

        commits = client.get("/api/commits").json()["items"]
        assert len(commits) == 1 and commits[0]["is_head"] is True

        undo_resp = client.post("/api/undo", json={"expected_head": commits[0]["id"]})
        assert undo_resp.status_code == 202
        _wait_job(client, undo_resp.json()["job_id"])

        assert client.get("/api/tags").json()["items"] == []
        # Second undo with no commits left returns 409 immediately
        assert client.post("/api/undo", json={}).status_code == 409


def test_bearer_token_lifecycle_and_zero_copy_exports(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        # Create valid token
        tok_resp = client.post("/api/tokens", json={"name": "ci-worker"})
        assert tok_resp.status_code == 201
        tok = tok_resp.json()

        # Valid bearer passes
        ok_resp = client.get("/api/schema", headers={"Authorization": f"Bearer {tok['secret']}"})
        assert ok_resp.status_code == 200

        # Invalid bearer rejected with 401
        bad_resp = client.get("/api/schema", headers={"Authorization": "Bearer wrong_secret"})
        assert bad_resp.status_code == 401

        # Expired token rejected with 401
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        exp_tok = client.post("/api/tokens", json={"name": "expired", "expires_at": past}).json()
        assert (
            client.get("/api/schema", headers={"Authorization": f"Bearer {exp_tok['secret']}"}).status_code
            == 401
        )

        # Revoke token -> 401
        assert client.delete(f"/api/tokens/{tok['id']}").status_code == 204
        assert (
            client.get("/api/schema", headers={"Authorization": f"Bearer {tok['secret']}"}).status_code
            == 401
        )

    # Zero-Copy RustFS/S3 Label Studio & Hugging Face export check
    ds = Dataset(data_dir=tmp_path / "export_ds")
    ds.add_samples([{"id": 1, "path": "train/001.jpg", "filename": "001.jpg", "width": 1000, "height": 800, "tags": ["vehicle"]}])
    ds.set_labels(
        "gt",
        [{"sample_id": 1, "value": [{"label": "car", "confidence": 1.0, "bbox": [0.1, 0.2, 0.3, 0.4]}]}],
    )

    ls_path = tmp_path / "ls_tasks.json"
    hf_path = tmp_path / "metadata.jsonl"
    ds.export("label_studio", str(ls_path), label_field="gt", storage_prefix="s3://rustfs-bucket")
    ds.export("huggingface", str(hf_path), label_field="gt", storage_prefix="s3://rustfs-bucket")

    ls_data = json.loads(ls_path.read_text(encoding="utf-8"))
    assert ls_data[0]["data"]["image"] == "s3://rustfs-bucket/train/001.jpg"
    assert len(ls_data[0]["annotations"][0]["result"]) == 2

    hf_line = json.loads(hf_path.read_text(encoding="utf-8").strip())
    assert hf_line["image_path"] == "s3://rustfs-bucket/train/001.jpg"
    assert hf_line["objects"]["category"] == ["car"]
