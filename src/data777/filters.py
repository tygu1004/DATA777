"""Filter and Selection descriptors (docs/api.md) with base64url wire encoding/decoding."""

from __future__ import annotations

import base64
import json
from typing import Any, Literal

from pydantic import BaseModel, Field


class Predicate(BaseModel):
    field: str
    op: str
    value: Any = None


class NearField(BaseModel):
    field: str
    sample_id: int | None = None
    vector: list[float] | None = None


class SortSpec(BaseModel):
    field: str | None = None
    dir: Literal["asc", "desc"] | None = None
    near: NearField | None = None


class Stage(BaseModel):
    type: Literal["match", "sort", "sample", "rollup"]
    match: list[Predicate] | None = None
    sort: SortSpec | None = None
    size: int | None = None
    balance: dict[str, Any] | None = None
    seed: int | None = None
    by: str | None = None


class Filter(BaseModel):
    stages: list[Stage] = Field(default_factory=list)


class Selection(BaseModel):
    mode: Literal["explicit", "filter"]
    ids: list[int] | None = None
    filter: Filter | dict[str, Any] | None = None
    excluded: list[int] | None = None


def dump_model(x: BaseModel | dict[str, Any] | None) -> dict[str, Any] | None:
    if x is None:
        return None
    if isinstance(x, BaseModel):
        return x.model_dump(exclude_none=True)
    return x


def encode_filter(flt: BaseModel | dict[str, Any] | None) -> str:
    """Encode filter descriptor as unpadded base64url string."""
    data = dump_model(flt)
    if not data or not data.get("stages"):
        return ""
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_filter(encoded: str | None) -> Filter:
    """Decode unpadded base64url filter string into Filter model."""
    if not encoded:
        return Filter()
    padding = "=" * (-len(encoded) % 4)
    try:
        raw = base64.urlsafe_b64decode(encoded + padding)
        data = json.loads(raw.decode("utf-8"))
        return Filter.model_validate(data)
    except Exception as exc:
        raise ValueError(f"invalid filter parameter: {exc}") from exc
