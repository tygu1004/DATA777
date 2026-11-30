"""Rerun 3D + Multi-Camera `.rrd` streamer and Autonomous Driving Demo Scene Generator."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image, ImageDraw

from .models import FieldDef, Sample
from .storage.source import classify_media, load_point_cloud_xyz

if TYPE_CHECKING:
    from .catalog.lance_store import LanceCatalog
    from .storage.source import StorageSource


def _label_rgb(label: str) -> list[int]:
    digest = hashlib.md5(label.encode("utf-8")).digest()
    # Vibrant high-contrast palette for dark 3D viewport
    palette = [
        [56, 189, 248],   # sky cyan
        [52, 211, 153],   # emerald
        [251, 191, 36],   # amber
        [244, 114, 182],  # pink
        [167, 139, 250],  # violet
        [248, 113, 113],  # coral red
    ]
    return palette[digest[0] % len(palette)]


def _height_colors(xyz: np.ndarray) -> np.ndarray:
    if len(xyz) == 0:
        return np.zeros((0, 3), dtype=np.uint8)
    z = xyz[:, 2]
    z_lo, z_hi = float(np.percentile(z, 5)), float(np.percentile(z, 95))
    t = np.clip((z - z_lo) / max(z_hi - z_lo, 0.5), 0.0, 1.0)
    r = (35 + 215 * t).astype(np.uint8)
    g = (215 - 35 * np.abs(t - 0.5)).astype(np.uint8)
    b = (245 * (1.0 - t * 0.82)).astype(np.uint8)
    return np.stack([r, g, b], axis=1)


def _log_sample_at_time(
    rec: Any,
    rr: Any,
    sample: Sample,
    source: "StorageSource",
    min_confidence: float = 0.0,
) -> None:
    rec.set_time("time", duration=float(sample.t))
    classified = classify_media(sample.path)
    media_type, fmt = classified if classified else (sample.media_type, sample.format)

    if media_type == "point_cloud":
        raw = source.read_bytes(sample.path)
        xyz = load_point_cloud_xyz(raw, fmt)
        colors = _height_colors(xyz)
        entity = f"world/{sample.slice or 'lidar'}"
        rec.log(entity, rr.Points3D(xyz, colors=colors, radii=0.09))
    elif media_type == "image":
        raw = source.read_bytes(sample.path)
        mime = "image/png" if fmt == "png" else ("image/gif" if fmt == "gif" else "image/jpeg")
        cam_name = sample.slice or "camera"
        cam_entity = f"cameras/{cam_name}"
        rec.log(cam_entity, rr.EncodedImage(contents=raw, media_type=mime))

        # Log 2D bounding boxes overlaid on this camera view
        mins: list[list[float]] = []
        sizes: list[list[float]] = []
        labels_2d: list[str] = []
        colors_2d: list[list[int]] = []
        w = max(sample.width, 1)
        h = max(sample.height, 1)
        for values in (sample.labels or {}).values():
            for lv in values:
                d = lv.model_dump() if hasattr(lv, "model_dump") else dict(lv)
                conf = d.get("confidence")
                if isinstance(conf, (int, float)) and conf < min_confidence:
                    continue
                bbox = d.get("bbox")
                if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                    lbl = str(d.get("label", "obj"))
                    mins.append([float(bbox[0]) * w, float(bbox[1]) * h])
                    sizes.append([float(bbox[2]) * w, float(bbox[3]) * h])
                    labels_2d.append(f"{lbl} {conf:.2f}" if isinstance(conf, (int, float)) else lbl)
                    colors_2d.append(_label_rgb(lbl))
        if mins:
            rec.log(
                f"{cam_entity}/detections",
                rr.Boxes2D(mins=mins, sizes=sizes, labels=labels_2d, colors=colors_2d),
            )

    # Log any 3D cuboid annotations attached to this sample onto `world/annotations_3d`
    centers: list[list[float]] = []
    box_sizes: list[list[float]] = []
    rotations: list[Any] = []
    labels_3d: list[str] = []
    colors_3d: list[list[int]] = []

    for values in (sample.labels or {}).values():
        for lv in values:
            d = lv.model_dump() if hasattr(lv, "model_dump") else dict(lv)
            conf = d.get("confidence")
            if isinstance(conf, (int, float)) and conf < min_confidence:
                continue
            center = d.get("center")
            size = d.get("size")
            if isinstance(center, (list, tuple)) and len(center) == 3 and isinstance(size, (list, tuple)) and len(size) == 3:
                lbl = str(d.get("label", "object"))
                yaw = float(d.get("yaw", 0.0))
                centers.append([float(c) for c in center])
                box_sizes.append([float(s) for s in size])
                rotations.append(rr.RotationAxisAngle([0.0, 0.0, 1.0], yaw))
                labels_3d.append(f"{lbl} {conf:.2f}" if isinstance(conf, (int, float)) else lbl)
                colors_3d.append(_label_rgb(lbl))

    if centers:
        rec.log(
            "world/boxes_3d",
            rr.Boxes3D(
                centers=centers,
                sizes=box_sizes,
                rotations=rotations,
                labels=labels_3d,
                colors=colors_3d,
            ),
        )


def build_rerun_rrd_for_sample(
    catalog: "LanceCatalog",
    source: "StorageSource",
    sample_id: int,
    *,
    at_commit: int | None = None,
    min_confidence: float = 0.0,
) -> bytes:
    """Streams either a native `.rrd` file (Zero-Copy) or dynamically composes a 3D+Multi-Cam `.rrd` scene."""
    sample = catalog.get_sample(sample_id, at_commit=at_commit)
    if sample.media_type == "rerun" or sample.path.lower().endswith(".rrd"):
        return source.read_bytes(sample.path)

    import rerun as rr
    import rerun.blueprint as rrb

    samples_to_log = (
        catalog.get_group_samples(sample.group_id, at_commit=at_commit)
        if sample.group_id > 0
        else [sample]
    )

    rec = rr.RecordingStream(f"data777_scene_{sample.group_id or sample.id}")
    mem = rec.memory_recording()

    # Build an autonomous-driving cockpit blueprint (3D LiDAR panoramic top + camera strip bottom)
    cam_slices = sorted(
        {
            s.slice or "camera"
            for s in samples_to_log
            if (classify_media(s.path) or (s.media_type, ""))[0] == "image"
        }
    )
    has_3d = any(
        (classify_media(s.path) or (s.media_type, ""))[0] == "point_cloud"
        or any("center" in (lv if isinstance(lv, dict) else lv.model_dump()) for vals in (s.labels or {}).values() for lv in vals)
        for s in samples_to_log
    )
    if has_3d and cam_slices:
        # Order left -> front -> right naturally when present
        preferred = ["cam_left", "cam_front", "cam_right"]
        ordered_cams = [c for c in preferred if c in cam_slices] + [c for c in cam_slices if c not in preferred]
        cam_views = [rrb.Spatial2DView(origin=f"/cameras/{c}", name=c) for c in ordered_cams]
        rec.send_blueprint(
            rrb.Blueprint(
                rrb.Vertical(
                    rrb.Spatial3DView(origin="/world", name="3D LiDAR & Objects"),
                    rrb.Horizontal(*cam_views),
                    row_shares=[2.1, 1.0],
                )
            )
        )

    rec.log("world", rr.ViewCoordinates.RIGHT_HAND_Z_UP, static=True)

    # Draw subtle ego vehicle box at origin in 3D space
    rec.log(
        "world/ego_vehicle",
        rr.Boxes3D(
            centers=[[0.0, 0.0, 0.75]],
            sizes=[[4.6, 1.95, 1.5]],
            colors=[[129, 140, 248]],
            labels=["ego"],
        ),
        static=True,
    )

    for s in samples_to_log:
        _log_sample_at_time(rec, rr, s, source, min_confidence=min_confidence)

    return mem.drain_as_bytes()


def generate_autonomous_driving_demo(
    catalog: "LanceCatalog",
    output_dir: str | Path | None = None,
    num_frames: int = 8,
) -> dict[str, Any]:
    """Generates a multi-frame autonomous driving episode (360° LiDAR + 3 Cameras + 3D & 2D Boxes) into Lance."""
    scene_dir = Path(output_dir) if output_dir else (catalog.data_dir / "driving_demo_scene")
    scene_dir.mkdir(parents=True, exist_ok=True)

    if "objects_3d" not in catalog.custom_fields_map():
        catalog.define_field(FieldDef(name="objects_3d", kind="labels", type="cuboid_3d"))
    if "detections_2d" not in catalog.custom_fields_map():
        catalog.define_field(FieldDef(name="detections_2d", kind="labels", type="detection"))

    # Choose a fresh group_id
    ds = catalog.open_lance()
    next_group_id = 101
    if ds is not None and ds.count_rows() > 0:
        max_g = max(int(x or 0) for x in ds.to_table(columns=["group_id"])["group_id"].to_pylist())
        next_group_id = max(max_g + 1, 101)

    rng = np.random.default_rng(777)
    records: list[dict[str, Any]] = []

    # Simulated traffic actors: [label, x0, vx, y0, vy, length, width, height, yaw, conf]
    actors = [
        ("car", 14.0, 2.2, -1.8, 0.0, 4.5, 1.9, 1.55, 0.0, 0.96),
        ("truck", 24.0, -1.5, 2.2, 0.0, 7.2, 2.4, 2.8, math.pi, 0.91),
        ("pedestrian", 10.5, 0.0, 4.2, -0.55, 0.75, 0.75, 1.75, -math.pi / 2, 0.87),
        ("cyclist", 17.0, 3.0, -4.0, 0.1, 1.85, 0.7, 1.65, 0.05, 0.82),
    ]

    for frame_idx in range(num_frames):
        t_sec = round(frame_idx * 0.2, 2)

        # 1. Synthesize realistic 360-degree multi-ring LiDAR scan + actor surface points
        ring_pts: list[np.ndarray] = []
        for ring_r in np.linspace(4.0, 38.0, 22):
            angles = np.linspace(0, 2 * np.pi, 140, endpoint=False) + rng.normal(0, 0.008, 140)
            xs = ring_r * np.cos(angles)
            ys = ring_r * np.sin(angles)
            zs = rng.normal(-0.02, 0.03, 140)
            ring_pts.append(np.stack([xs, ys, zs], axis=1))

        # Roadside buildings/walls at y = +-8.5m
        wall_x = rng.uniform(-15.0, 40.0, 450)
        wall_y = rng.choice([-8.8, 8.8], 450) + rng.normal(0, 0.12, 450)
        wall_z = rng.uniform(0.0, 4.2, 450)
        ring_pts.append(np.stack([wall_x, wall_y, wall_z], axis=1))

        cuboids_3d: list[dict[str, Any]] = []
        front_boxes_2d: list[dict[str, Any]] = []

        for lbl, x0, vx, y0, vy, length, width, height, yaw, conf in actors:
            cx = x0 + vx * t_sec
            cy = y0 + vy * t_sec
            cz = height / 2.0
            cuboids_3d.append(
                {
                    "label": lbl,
                    "confidence": conf,
                    "center": [round(cx, 3), round(cy, 3), round(cz, 3)],
                    "size": [length, width, height],
                    "yaw": round(yaw, 3),
                }
            )
            # Dense LiDAR reflections on actor bounding box surface
            ax = rng.uniform(cx - length / 2, cx + length / 2, 110)
            ay = rng.uniform(cy - width / 2, cy + width / 2, 110)
            az = rng.uniform(0.05, height, 110)
            ring_pts.append(np.stack([ax, ay, az], axis=1))

            # Project actors in front of ego (cx > 3m) onto cam_front normalized 2D image [640x360]
            if cx > 3.5 and abs(cy / cx) < 0.75:
                fx = 0.5 - (cy / cx) * 0.68
                fy = 0.52 - ((cz - 1.1) / cx) * 0.85
                bw = min(0.45, max(0.05, (width / cx) * 0.85))
                bh = min(0.6, max(0.08, (height / cx) * 1.15))
                x_min = float(np.clip(fx - bw / 2, 0.01, 0.95))
                y_min = float(np.clip(fy - bh / 2, 0.05, 0.90))
                front_boxes_2d.append(
                    {
                        "label": lbl,
                        "confidence": conf,
                        "bbox": [
                            round(x_min, 4),
                            round(y_min, 4),
                            round(min(bw, 1.0 - x_min), 4),
                            round(min(bh, 1.0 - y_min), 4),
                        ],
                    }
                )

        xyz_all = np.concatenate(ring_pts, axis=0).astype(np.float32)
        lidar_path = scene_dir / f"lidar_f{frame_idx:02d}.npy"
        np.save(lidar_path, xyz_all)

        records.append(
            {
                "path": str(lidar_path),
                "filename": lidar_path.name,
                "width": 0,
                "height": 0,
                "filesize": lidar_path.stat().st_size,
                "format": "npy",
                "media_type": "point_cloud",
                "group_id": next_group_id,
                "t": t_sec,
                "slice": "lidar",
                "tags": ["driving_demo", "3d_scene"],
                "labels": {"objects_3d": cuboids_3d},
            }
        )

        # 2. Synthesize synchronized camera views (`cam_front`, `cam_left`, `cam_right`)
        cam_specs = [
            ("cam_front", (18, 28, 48), front_boxes_2d),
            ("cam_left", (22, 34, 44), []),
            ("cam_right", (28, 26, 46), []),
        ]
        for cam_slice, sky_rgb, dets_2d in cam_specs:
            W, H = 640, 360
            img = Image.new("RGB", (W, H), sky_rgb)
            draw = ImageDraw.Draw(img)
            # Horizon & asphalt road with perspective lane markings
            draw.rectangle([0, H // 2, W, H], fill=(24, 27, 34))
            draw.line([(0, H // 2), (W, H // 2)], fill=(65, 85, 125), width=2)
            dash_shift = int((frame_idx * 28) % 80)
            draw.line([(W // 2, H // 2 + 10), (W // 2 - 160 + dash_shift, H)], fill=(180, 190, 210), width=2)
            draw.line([(W // 2, H // 2 + 10), (W // 2 + 160 - dash_shift, H)], fill=(180, 190, 210), width=2)

            # Render visible 2D silhouette shapes for cam_front actors
            for det in dets_2d:
                bx, by, bw, bh = det["bbox"]
                x0_px, y0_px = int(bx * W), int(by * H)
                x1_px, y1_px = int((bx + bw) * W), int((by + bh) * H)
                c = tuple(_label_rgb(det["label"]))
                draw.rectangle([x0_px, y0_px, x1_px, y1_px], fill=(c[0] // 3, c[1] // 3, c[2] // 3), outline=c, width=2)

            draw.text((14, 12), f"{cam_slice.upper()}  |  t = {t_sec:.2f}s  |  Group #{next_group_id}", fill=(210, 225, 255))
            cam_path = scene_dir / f"{cam_slice}_f{frame_idx:02d}.jpg"
            img.save(cam_path, format="JPEG", quality=88)

            records.append(
                {
                    "path": str(cam_path),
                    "filename": cam_path.name,
                    "width": W,
                    "height": H,
                    "filesize": cam_path.stat().st_size,
                    "format": "jpeg",
                    "media_type": "image",
                    "group_id": next_group_id,
                    "t": t_sec,
                    "slice": cam_slice,
                    "tags": ["driving_demo", "3d_scene"],
                    "labels": {"detections_2d": dets_2d} if dets_2d else {},
                }
            )

    added = catalog.add_samples(records)
    return {
        "group_id": next_group_id,
        "frames": num_frames,
        "samples_added": added,
        "slices": ["lidar", "cam_front", "cam_left", "cam_right"],
    }
