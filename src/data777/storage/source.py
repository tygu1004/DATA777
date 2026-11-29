"""Storage abstraction (Local FS & S3/RustFS) and Pillow-based thumbnail/preview cache."""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Protocol

from PIL import Image, ImageOps

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".avi", ".mkv"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS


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
    return None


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
    """Generates and caches resized JPEG thumbnails/previews in sharded directories."""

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
