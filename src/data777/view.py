"""FiftyOne-inspired fluent View mixin + Remote HTTP View."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterator, Literal

from pydantic import BaseModel

from .expressions import ViewExpression
from .filters import Filter, NearField, Predicate, SortSpec, Stage, dump_model

if TYPE_CHECKING:
    from .client import Client
    from .models import FieldDef, FieldFacet, Sample


def coerce_filter(flt: BaseModel | dict[str, Any] | None) -> Filter:
    if flt is None:
        return Filter()
    if isinstance(flt, Filter):
        return flt.model_copy(deep=True)
    data = dump_model(flt) or {}
    return Filter.model_validate(data)


class FluentViewMixin:
    """Provides FiftyOne-style chainable view operations (`match`, `match_tags`, `filter_labels`, `sort_by`, `take`)."""

    filter: Filter

    def _clone_with_stage(self, stage: Stage) -> Any:
        raise NotImplementedError

    def match(self, expr: ViewExpression | Predicate | list[Predicate] | dict[str, Any]) -> Any:
        if isinstance(expr, ViewExpression):
            preds = expr.to_predicates()
        elif isinstance(expr, Predicate):
            preds = [expr]
        elif isinstance(expr, dict):
            preds = [Predicate.model_validate(expr)]
        else:
            preds = [p if isinstance(p, Predicate) else Predicate.model_validate(p) for p in expr]
        return self._clone_with_stage(Stage(type="match", match=preds))

    def match_tags(self, tags: str | list[str], mode: Literal["all", "any", "none"] = "any") -> Any:
        tag_list = [tags] if isinstance(tags, str) else list(tags)
        return self._clone_with_stage(
            Stage(type="match", match=[Predicate(field="tags", op=mode, value=tag_list)])
        )

    def filter_labels(self, field: str, expr: ViewExpression | Predicate | list[Predicate]) -> Any:
        if isinstance(expr, ViewExpression):
            sub_preds = expr.to_predicates()
        elif isinstance(expr, Predicate):
            sub_preds = [expr]
        else:
            sub_preds = list(expr)
        return self._clone_with_stage(
            Stage(type="match", match=[Predicate(field=field, op="elem_match", value=sub_preds)])
        )

    def sort_by(self, field: str, reverse: bool = False) -> Any:
        return self._clone_with_stage(
            Stage(type="sort", sort=SortSpec(field=field, dir="desc" if reverse else "asc"))
        )

    def sort_by_similarity(
        self,
        field: str,
        query: int | list[float],
    ) -> Any:
        near = (
            NearField(field=field, sample_id=query)
            if isinstance(query, int)
            else NearField(field=field, vector=list(query))
        )
        return self._clone_with_stage(Stage(type="sort", sort=SortSpec(near=near)))

    def take(self, size: int, seed: int | None = None) -> Any:
        return self._clone_with_stage(Stage(type="sample", size=size, seed=seed))

    def to_hf_dataset(self, label_field: str | None = None) -> Any:
        from . import export as _export

        return _export.to_hf_dataset(self, label_field=label_field)  # type: ignore[arg-type]

    def to_pytorch(
        self,
        transform: Any | None = None,
        storage_prefix: str = "",
        s3_client: Any | None = None,
    ) -> Any:
        from .torch import StreamingDataset

        return StreamingDataset(
            self, transform=transform, storage_prefix=storage_prefix, s3_client=s3_client
        )

    def export(
        self,
        format: str,
        path: str,
        label_field: str | None = None,
        storage_prefix: str = "",
    ) -> None:
        from . import export as _export

        exporters: dict[str, Any] = {
            "coco": _export.export_coco,
            "yolo": _export.export_yolo,
            "label_studio": _export.export_label_studio,
            "huggingface": _export.export_huggingface,
            "hf": _export.export_huggingface,
            "jsonl": _export.export_jsonl,
            "parquet": _export.export_parquet,
        }
        if format not in exporters:
            raise ValueError(f"unknown export format {format!r}, want one of {sorted(exporters)}")
        exporters[format](self, path, label_field=label_field, storage_prefix=storage_prefix)


class View(FluentViewMixin):
    """Remote HTTP View pinned optionally to a specific commit (`at_commit`)."""

    def __init__(
        self,
        client: "Client",
        filter: BaseModel | dict[str, Any] | None = None,
        at_commit: int | None = None,
    ):
        self._client = client
        self.filter: Filter = coerce_filter(filter)
        self.at_commit = at_commit

    def _clone_with_stage(self, stage: Stage) -> "View":
        next_flt = self.filter.model_copy(deep=True)
        next_flt.stages.append(stage)
        return View(self._client, filter=next_flt, at_commit=self.at_commit)

    def schema(self) -> list["FieldDef"]:
        return self._client.schema()

    def samples(self) -> Iterator["Sample"]:
        return self._client.samples(self.filter, at_commit=self.at_commit)

    def __iter__(self) -> Iterator["Sample"]:
        return self.samples()

    def __len__(self) -> int:
        return self.count()

    def count(self) -> int:
        return self._client.count(self.filter, at_commit=self.at_commit)

    def facets(self) -> list["FieldFacet"]:
        return self._client.facets(self.filter, at_commit=self.at_commit)
