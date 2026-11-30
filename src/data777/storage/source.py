"""Storage abstraction (Local FS & S3/RustFS), point-cloud loaders, and thumbnail/BEV cache."""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Protocol

import numpy as np
from PIL import Image, ImageDraw, ImageOps

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".avi", ".mkv"}
POINT_CLOUD_EXTS = {".ply", ".pcd", ".bin", ".npy", ".npz"}
RERUN_EXTS = {".rrd"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | POINT_CLOUD_EXTS | RERUN_EXTS


def classify_media(path: str) -> tuple[str, str] | None:
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXTS:
        fmt = ext.lstrip(".")
        if fmt == "jpg":
            fmt = "jpeg"
        elif fmt == "tif":
            fmt = "tiff"
        return "image", fmt
    if ext in VIDEO_EXTS:
        return "video", ext.lstrip(".")
    if ext in POINT_CLOUD_EXTS:
        return "point_cloud", ext.lstrip(".")
    if ext in RERUN_EXTS:
        return "rerun", "rrd"
    return None


def load_point_cloud_xyz(raw: bytes, fmt: str) -> np.ndarray:
    """Loads 3D point cloud coordinates as an (N, 3) float32 array from .npy, .npz, .bin, .ply, or .pcd."""
    fmt = fmt.lower().lstrip(".")
    if fmt == "npy":
        arr = np.load(io.BytesIO(raw))
        return np.asarray(arr[:, :3], dtype=np.float32)
    if fmt == "npz":
        npz = np.load(io.BytesIO(raw))
        first_key = list(npz.keys())[0]
        return np.asarray(npz[first_key][:, :3], dtype=np.float32)
    if fmt == "bin":
        # Standard KITTI / Waymo / nuScenes float32 (x, y, z, intensity)
        floats = np.frombuffer(raw, dtype=np.float32)
        cols = 4 if len(floats) % 4 == 0 else (5 if len(floats) % 5 == 0 else 3)
        return floats[: (len(floats) // cols) * cols].reshape(-1, cols)[:, :3]
    if fmt in ("ply", "pcd"):
        text = raw.decode("utf-8", errors="ignore").splitlines()
        header_end = 0
        for idx, line in enumerate(text):
            s = line.strip().lower()
            if s in ("end_header",) or s.startswith("data ascii"):
                header_end = idx + 1
                break
        pts: list[list[float]] = []
        for line in text[header_end:]:
            parts = line.strip().split()
            if len(parts) >= 3:
                try:
                    pts.append([float(parts[0]), float(parts[1]), float(parts[2])])
                except ValueError:
                    continue
        return np.asarray(pts, dtype=np.float32) if pts else np.zeros((0, 3), dtype=np.float32)
    return np.zeros((0, 3), dtype=np.float32)


def render_bev_thumbnail(xyz: np.ndarray, size: int = 256) -> Image.Image:
    """Renders a crisp Bird's-Eye-View (BEV) LiDAR radar image colored by height (Z)."""
    img = Image.new("RGB", (size, size), (9, 12, 22))
    draw = ImageDraw.Draw(img)
    cx, cy = size // 2, size // 2

    # Concentric range rings (15m, 30m, 45m) + crosshairs
    for r_frac in (0.28, 0.56, 0.84):
        r = int((size // 2) * r_frac)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(24, 34, 56), width=1)
    draw.line([(cx, 0), (cx, size)], fill=(20, 30, 48), width=1)
    draw.line([(0, cy), (size, cy)], fill=(20, 30, 48), width=1)

    if len(xyz) > 0:
        span = max(float(np.percentile(np.abs(xyz[:, :2]), 98)), 10.0)
        scale = (size * 0.44) / span
        # X forward -> up (-y in image), Y left -> left (-x in image)
        px = np.clip((cx - xyz[:, 1] * scale).astype(np.int32), 0, size - 1)
        py = np.clip((cy - xyz[:, 0] * scale).astype(np.int32), 0, size - 1)

        z = xyz[:, 2]
        z_lo, z_hi = float(np.percentile(z, 5)), float(np.percentile(z, 95))
        t = np.clip((z - z_lo) / max(z_hi - z_lo, 0.5), 0.0, 1.0)

        arr = np.asarray(img).copy()
        # Cyan -> Emerald -> Amber height colormap
        r_col = (40 + 215 * t).astype(np.uint8)
        g_col = (210 - 40 * np.abs(t - 0.5)).astype(np.uint8)
        b_col = (245 * (1.0 - t * 0.85)).astype(np.uint8)
        arr[py, px, 0] = r_col
        arr[py, px, 1] = g_col
        arr[py, px, 2] = b_col
        img = Image.fromarray(arr)
        draw = ImageDraw.Draw(img)

    # Ego vehicle marker at center
    draw.rectangle([cx - 3, cy - 5, cx + 3, cy + 5], fill=(99, 102, 241), outline=(224, 231, 255))
    return img


class StorageSource(Protocol):
    def walk(self, root: str) -> Iterator[tuple[str, int]]: ...

    def read_bytes(self, path: str) -> bytes: ...


class LocalSource:
    """Reads immutable media files directly from local or network-mounted filesystem."""

    def walk(self, root: str) -> Iterator[tuple[str, int]]:
        root_path = Path(root)
        if root_path.is_file():
            if classify_media(str(root_path)) is not None:
                yield str(root_path), root_path.stat().st_size
            return
        if not root_path.exists():
            raise FileNotFoundError(f"index path does not exist: {root}")

        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames.sort()
            for fname in sorted(filenames):
                if fname.startswith("."):
                    continue
                full = os.path.join(dirpath, fname)
                if classify_media(full) is not None:
                    try:
                        size = os.path.getsize(full)
                    except OSError:
                        continue
                    yield full, size

    def read_bytes(self, path: str) -> bytes:
        with open(path, "rb") as f:
            return f.read()


@dataclass
class S3Config:
    bucket: str
    region: str = "us-east-1"
    endpoint: str = ""
    path_style: bool = True


class S3Source:
    """Reads objects directly from S3-compatible object storage (RustFS, AWS S3, R2, GCS)."""

    def __init__(self, cfg: S3Config):
        if not cfg.bucket:
            raise ValueError("s3 bucket is required")
        import boto3
        from botocore.config import Config

        s3_cfg = {"addressing_style": "path" if cfg.path_style else "auto"}
        self.bucket = cfg.bucket
        self.client = boto3.client(
            "s3",
            region_name=cfg.region or "us-east-1",
            endpoint_url=cfg.endpoint or None,
            config=Config(s3=s3_cfg),
        )

    def walk(self, root: str) -> Iterator[tuple[str, int]]:
        prefix = root.lstrip("/")
        if prefix.startswith(f"s3://{self.bucket}/"):
            prefix = prefix[len(f"s3://{self.bucket}/") :]
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if classify_media(key) is not None:
                    yield key, int(obj["Size"])

    def read_bytes(self, path: str) -> bytes:
        key = path.lstrip("/")
        if key.startswith(f"s3://{self.bucket}/"):
            key = key[len(f"s3://{self.bucket}/") :]
        resp = self.client.get_object(Bucket=self.bucket, Key=key)
        return resp["Body"].read()


def create_source(
    backend: str = "local",
    bucket: str = "",
    region: str = "us-east-1",
    endpoint: str = "",
    path_style: bool = True,
) -> StorageSource:
    if backend == "local":
        return LocalSource()
    if backend == "s3":
        return S3Source(S3Config(bucket=bucket, region=region, endpoint=endpoint, path_style=path_style))
    raise ValueError(f"unknown storage backend {backend!r} (want 'local' or 's3')")


class ThumbnailGenerator:
    """Generates and caches resized JPEG thumbnails/previews (including LiDAR BEV thumbnails)."""

    def __init__(self, cache_dir: str | Path, source: StorageSource, max_dim: int = 192, quality: int = 82):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.source = source
        self.max_dim = max_dim
        self.quality = quality

    def _cache_path(self, sample_id: int) -> Path:
        shard = self.cache_dir / f"{sample_id // 1000:05d}"
        return shard / f"{sample_id}.jpg"

    def get_or_generate(self, sample_id: int, src_path: str) -> Path:
        target = self._cache_path(sample_id)
        if target.exists():
            return target

        classified = classify_media(src_path)
        media_type, fmt = classified if classified else ("image", "jpeg")

        if media_type == "point_cloud":
            raw = self.source.read_bytes(src_path)
            xyz = load_point_cloud_xyz(raw, fmt)
            out = render_bev_thumbnail(xyz, size=min(max(self.max_dim, 256), 640))
        elif media_type == "rerun":
            out = render_bev_thumbnail(np.zeros((0, 3), dtype=np.float32), size=256)
        else:
            raw = self.source.read_bytes(src_path)
            with Image.open(io.BytesIO(raw)) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                    bg = Image.new("RGB", img.size, (15, 17, 26))
                    rgba = img.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[3])
                    out = bg
                else:
                    out = img.convert("RGB")
                out.thumbnail((self.max_dim, self.max_dim), Image.Resampling.LANCZOS)

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp.jpg")
        out.save(tmp, format="JPEG", quality=self.quality, optimize=True)
        os.replace(tmp, target)
        return target


def probe_image_dimensions(raw: bytes) -> tuple[int, int]:
    """Fast header-only dimension probe via Pillow without decoding full pixel raster."""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            return img.width, img.height
    except Exception:
        return 0, 0
