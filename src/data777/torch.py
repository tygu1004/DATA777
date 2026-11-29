"""Zero-Copy PyTorch Streaming Dataset for DATA777 (supports S3/RustFS, Local FS, and HTTP)."""

from __future__ import annotations

import io
import os
import urllib.request
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from PIL import Image
    from .models import Sample


class StreamingDataset:
    """PyTorch-compatible Dataset streaming images on-demand without local dataset duplication."""

    def __init__(
        self,
        view: Any,
        transform: Callable[["Image.Image"], Any] | None = None,
        storage_prefix: str = "",
        s3_client: Any | None = None,
    ):
        self.view = view
        self.transform = transform
        self.storage_prefix = storage_prefix.rstrip("/")
        self.s3_client = s3_client
        self._samples: list["Sample"] = list(view.samples())

    def __len__(self) -> int:
        return len(self._samples)

    def __getitem__(self, idx: int) -> tuple[Any, dict[str, Any]]:
        from PIL import Image

        sample = self._samples[idx]
        image_bytes: bytes

        if self.s3_client and self.storage_prefix.startswith("s3://"):
            bucket_and_key = self.storage_prefix[5:] + "/" + sample.path.lstrip("/")
            bucket, key = bucket_and_key.split("/", 1)
            response = self.s3_client.get_object(Bucket=bucket, Key=key)
            image_bytes = response["Body"].read()
        elif os.path.exists(sample.path):
            with open(sample.path, "rb") as f:
                image_bytes = f.read()
        elif hasattr(self.view, "_client"):
            client = self.view._client  # noqa: SLF001
            preview_url = f"{client.base_url}/api/previews/{sample.id}"
            req = urllib.request.Request(preview_url)
            auth = client.session.headers.get("Authorization")
            if auth:
                req.add_header("Authorization", str(auth))
            with urllib.request.urlopen(req) as resp:
                image_bytes = resp.read()
        else:
            raise FileNotFoundError(f"cannot stream sample {sample.id} at {sample.path!r}")

        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        if self.transform:
            img = self.transform(img)

        metadata = {
            "id": sample.id,
            "filename": sample.filename,
            "tags": sample.tags,
            "labels": sample.labels,
            "width": sample.width,
            "height": sample.height,
        }
        return img, metadata
