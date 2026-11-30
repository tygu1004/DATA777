"""Tests for 3D Cuboid schema, LiDAR BEV thumbnails, Multi-Sensor Slices, and Rerun .rrd streaming."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from data777.server import create_app


def test_driving_demo_slices_bev_thumb_and_rerun_rrd_stream(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "driving_data")
    with TestClient(app) as client:
        # 1. Trigger built-in operator `generate_driving_demo` (4 frames x 4 slices = 16 samples)
        op_resp = client.post("/api/operators/generate_driving_demo", json={"num_frames": 4})
        assert op_resp.status_code == 202
        job = client.get(f"/api/jobs/{op_resp.json()['job_id']}?wait=10").json()
        assert job["status"] == "succeeded", job
        res = job["result"]
        assert res["samples_added"] == 16
        group_id = res["group_id"]

        # 2. Verify /api/slices returns all 4 autonomous driving sensor slices
        slices = client.get("/api/slices").json()["items"]
        assert {s["slice"]: s["count"] for s in slices} == {
            "cam_front": 4,
            "cam_left": 4,
            "cam_right": 4,
            "lidar": 4,
        }

        # 3. Verify /api/groups/{group_id} returns all 16 synchronized group samples
        group_items = client.get(f"/api/groups/{group_id}").json()["items"]
        assert len(group_items) == 16

        # 4. Verify LiDAR point cloud sample generates a valid JPEG BEV radar thumbnail
        lidar_sample = next(s for s in group_items if s["slice"] == "lidar")
        assert len(lidar_sample["labels"]["objects_3d"]) == 4
        thumb_resp = client.get(f"/api/thumbnails/{lidar_sample['id']}")
        assert thumb_resp.status_code == 200
        assert thumb_resp.headers["content-type"] == "image/jpeg"
        assert len(thumb_resp.content) > 500

        # 5. Verify /api/rerun/sample/{id}.rrd streams valid Rerun RRD binary magic ("RRF2")
        rrd_resp = client.get(f"/api/rerun/sample/{lidar_sample['id']}.rrd")
        assert rrd_resp.status_code == 200
        assert rrd_resp.content[:4] == b"RRF2"
        assert len(rrd_resp.content) > 10_000
