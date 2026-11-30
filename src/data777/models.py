"""Core Pydantic data models for DATA777 (FiftyOne-compatible label & field schemas)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Classification(BaseModel):
    model_config = ConfigDict(extra="allow")
    label: str
    confidence: float | None = None


class Detection(BaseModel):
    model_config = ConfigDict(extra="allow")
    label: str
    confidence: float | None = None
    # Normalized [x, y, width, height] in [0, 1], matching FiftyOne's bounding_box convention
    bbox: tuple[float, float, float, float]


class Keypoints(BaseModel):
    model_config = ConfigDict(extra="allow")
    label: str
    points: list[tuple[float, float]]
    confidence: float | None = None


class Cuboid3D(BaseModel):
    """3D oriented bounding box for LiDAR / autonomous driving scenes (meters, right-handed)."""

    model_config = ConfigDict(extra="allow")
    label: str
    confidence: float | None = None
    center: tuple[float, float, float]
    size: tuple[float, float, float]
    yaw: float = 0.0


LABEL_TYPES: dict[str, type[BaseModel]] = {
    "classification": Classification,
    "detection": Detection,
    "keypoints": Keypoints,
    "cuboid_3d": Cuboid3D,
}


class FieldDef(BaseModel):
    name: str
    kind: Literal["scalar", "tags", "labels", "embedding"]
    type: str | None = None
    dims: int | None = None
    metric: str | None = None
    builtin: bool = False


class Sample(BaseModel):
    id: int
    path: str
    filename: str
    width: int = 0
    height: int = 0
    filesize: int = 0
    format: str = ""
    media_type: str = "image"
    parent_id: int = 0
    group_id: int = 0
    t: float = 0.0
    slice: str = ""
    duration: float = 0.0
    fps: float = 0.0
    tags: list[str] = Field(default_factory=list)
    labels: dict[str, list[Any]] = Field(default_factory=dict)
    scalars: dict[str, Any] = Field(default_factory=dict)


class TagCount(BaseModel):
    tag: str
    count: int


class FacetBucket(BaseModel):
    value: str
    count: int


class HistogramBin(BaseModel):
    low: float
    high: float
    count: int


class FieldFacet(BaseModel):
    field: str
    kind: str
    min: float | None = None
    max: float | None = None
    bins: list[HistogramBin] | None = None
    top_values: list[FacetBucket] | None = None


class Commit(BaseModel):
    id: int
    parent_id: int | None = None
    lance_version: int
    message: str
    kind: Literal["set", "patch", "index", "schema"]
    field: str = ""
    created_at: datetime
    affected_count: int = 0
    op_count: int = 0
    is_head: bool = False


class PatchItem(BaseModel):
    sample_id: int
    value: Any


class Progress(BaseModel):
    processed: int = 0
    total: int | None = None


class Job(BaseModel):
    id: str
    kind: str
    status: Literal["queued", "running", "succeeded", "failed", "canceled"]
    progress: Progress = Field(default_factory=Progress)
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    result: Any = None


class TokenMeta(BaseModel):
    id: str
    name: str
    created_at: datetime
    expires_at: datetime | None = None


class TokenSecret(TokenMeta):
    secret: str
