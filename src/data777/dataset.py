"""FiftyOne-style in-process Dataset, DatasetView, and `launch_app()` backed by Lance + DuckDB."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Iterator

from pydantic import BaseModel

from .catalog.lance_store import LanceCatalog
from .filters import Filter, Selection, Stage
from .models import LABEL_TYPES, Commit, FieldDef, FieldFacet, PatchItem, Sample, TagCount
from .storage.source import StorageSource, create_source
from .view import FluentViewMixin, coerce_filter


def _hydrate_typed_labels(sample: Sample, schema_map: dict[str, FieldDef]) -> Sample:
    if not sample.labels:
        return sample
    typed: dict[str, list[Any]] = {}
    for fname, items in sample.labels.items():
        fdef = schema_map.get(fname)
        model = LABEL_TYPES.get(fdef.type) if fdef and fdef.type else None
        typed[fname] = [model(**it) if (model and isinstance(it, dict)) else it for it in items]
    return sample.model_copy(update={"labels": typed})


class DatasetView(FluentViewMixin):
    """In-process view over a `Dataset` executing directly on Lance + DuckDB with zero HTTP overhead."""

    def __init__(
        self,
        dataset: "Dataset",
        filter: BaseModel | dict[str, Any] | None = None,
        at_commit: int | None = None,
    ):
        self.dataset = dataset
        self.filter: Filter = coerce_filter(filter)
        self.at_commit = at_commit

    def _clone_with_stage(self, stage: Stage) -> "DatasetView":
        next_flt = self.filter.model_copy(deep=True)
        next_flt.stages.append(stage)
        return DatasetView(self.dataset, filter=next_flt, at_commit=self.at_commit)

    def schema(self) -> list[FieldDef]:
        return self.dataset.schema()

    def count(self) -> int:
        return self.dataset.catalog.count_samples(self.filter, at_commit=self.at_commit)

    def __len__(self) -> int:
        return self.count()

    def samples(self, batch_size: int = 200) -> Iterator[Sample]:
        schema_map = {f.name: f for f in self.schema()}
        cursor: str | None = None
        while True:
            res = self.dataset.catalog.list_samples(
                self.filter, limit=batch_size, cursor=cursor, at_commit=self.at_commit
            )
            for s in res.items:
                yield _hydrate_typed_labels(s, schema_map)
            cursor = res.next_cursor
            if not cursor:
                return

    def __iter__(self) -> Iterator[Sample]:
        return self.samples()

    def first(self) -> Sample | None:
        schema_map = {f.name: f for f in self.schema()}
        res = self.dataset.catalog.list_samples(self.filter, offset=0, limit=1, at_commit=self.at_commit)
        return _hydrate_typed_labels(res.items[0], schema_map) if res.items else None

    def tag_counts(self) -> list[TagCount]:
        return self.dataset.catalog.tag_counts(self.filter, at_commit=self.at_commit)

    def facets(self) -> list[FieldFacet]:
        return self.dataset.catalog.facets(self.filter, at_commit=self.at_commit)

    def tag_samples(self, tag: str, message: str | None = None) -> Commit:
        sel = Selection(mode="filter", filter=self.filter)
        return self.dataset.catalog.apply_set(
            sel, "tags", "add", tag, message or f'add "{tag}"'
        )

    def untag_samples(self, tag: str, message: str | None = None) -> Commit:
        sel = Selection(mode="filter", filter=self.filter)
        return self.dataset.catalog.apply_set(
            sel, "tags", "remove", tag, message or f'remove "{tag}"'
        )


class Dataset(DatasetView):
    """FiftyOne-inspired multimodal Dataset backed directly by Lance + DuckDB."""

    def __init__(
        self,
        data_dir: str | Path = "./devdata",
        dataset_uri: str | None = None,
        storage_options: dict[str, str] | None = None,
        source: StorageSource | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.catalog = LanceCatalog(
            data_dir=self.data_dir,
            dataset_uri=dataset_uri,
            storage_options=storage_options,
        )
        self.source = source or create_source("local")
        super().__init__(self, filter=Filter(), at_commit=None)

    def view(
        self,
        filter: BaseModel | dict[str, Any] | None = None,
        at_commit: int | None = None,
    ) -> DatasetView:
        return DatasetView(self, filter=filter, at_commit=at_commit)

    def checkout(self, commit_id: int) -> DatasetView:
        """Returns a read-only time-travel view pinned to `commit_id`."""
        return DatasetView(self, filter=Filter(), at_commit=commit_id)

    def schema(self) -> list[FieldDef]:
        return self.catalog.schema()

    def add_sample_field(
        self,
        name: str,
        kind: str = "scalar",
        field_type: str | None = None,
        dims: int | None = None,
        metric: str | None = None,
    ) -> FieldDef:
        return self.catalog.define_field(
            FieldDef(name=name, kind=kind, type=field_type, dims=dims, metric=metric)  # type: ignore[arg-type]
        )

    def add_samples(self, samples: list[dict[str, Any]]) -> int:
        return self.catalog.add_samples(samples)

    def index_dir(self, path: str) -> dict[str, int]:
        return self.catalog.index_media(path, self.source)

    def set_labels(
        self,
        field: str,
        patches: list[PatchItem | dict[str, Any]],
        label_type: str = "detection",
        message: str | None = None,
    ) -> Commit:
        if field not in self.catalog.custom_fields_map():
            self.add_sample_field(field, kind="labels", field_type=label_type)
        return self.catalog.apply_patch(field, patches, message or f"patch {field}")

    def upsert_embeddings(self, field: str, items: list[dict[str, Any]]) -> None:
        self.catalog.upsert_embeddings(field, items)

    def commits(self, limit: int = 50) -> list[Commit]:
        return self.catalog.list_commits(0, limit)

    def undo(self, expected_head: int | None = None) -> int | None:
        return self.catalog.undo(expected_head=expected_head)

    # --- FiftyOne-style Brain & Importers ---

    def compute_visual_embeddings(self, field: str = "visual_emb") -> dict[str, Any]:
        from . import brain

        return brain.compute_visual_embeddings(self.catalog, self.source, field=field)

    def compute_uniqueness(
        self, embedding_field: str = "visual_emb", output_field: str = "uniqueness"
    ) -> dict[str, Any]:
        from . import brain

        return brain.compute_uniqueness(
            self.catalog, embedding_field=embedding_field, output_field=output_field
        )

    def tag_near_duplicates(
        self,
        embedding_field: str = "visual_emb",
        threshold: float = 0.985,
        tag: str = "near_duplicate",
    ) -> dict[str, Any]:
        from . import brain

        return brain.tag_near_duplicates(
            self.catalog, embedding_field=embedding_field, threshold=threshold, tag=tag
        )

    def random_split(
        self, train_ratio: float = 0.8, val_ratio: float = 0.1, seed: int = 42
    ) -> dict[str, Any]:
        from . import brain

        return brain.random_split(
            self.catalog, train_ratio=train_ratio, val_ratio=val_ratio, seed=seed
        )

    def project_embeddings_2d(self, field: str = "visual_emb") -> list[dict[str, Any]]:
        from . import brain

        return brain.project_embeddings_2d(
            self.catalog, field=field, flt=self.filter, at_commit=self.at_commit
        )

    def generate_driving_demo(self, num_frames: int = 8) -> dict[str, Any]:
        from .rerun_bridge import generate_autonomous_driving_demo

        return generate_autonomous_driving_demo(self.catalog, num_frames=num_frames)

    @classmethod
    def from_dir(cls, images_dir: str | Path, data_dir: str | Path = "./devdata") -> "Dataset":
        ds = cls(data_dir=data_dir)
        ds.index_dir(str(images_dir))
        return ds

    @classmethod
    def from_coco(
        cls,
        images_dir: str | Path,
        annotations_path: str | Path,
        data_dir: str | Path = "./devdata",
        label_field: str = "ground_truth",
    ) -> "Dataset":
        from . import importers

        ds = cls(data_dir=data_dir)
        importers.import_coco(ds, images_dir, annotations_path, label_field=label_field)
        return ds

    @classmethod
    def from_yolo(
        cls,
        dataset_dir: str | Path,
        data_dir: str | Path = "./devdata",
        label_field: str = "ground_truth",
        split: str | None = None,
    ) -> "Dataset":
        from . import importers

        ds = cls(data_dir=data_dir)
        importers.import_yolo(ds, dataset_dir, label_field=label_field, split=split)
        return ds

    @classmethod
    def from_jsonl(cls, jsonl_path: str | Path, data_dir: str | Path = "./devdata") -> "Dataset":
        from . import importers

        ds = cls(data_dir=data_dir)
        importers.import_jsonl(ds, jsonl_path)
        return ds

    @classmethod
    def from_parquet(cls, parquet_path: str | Path, data_dir: str | Path = "./devdata") -> "Dataset":
        from . import importers

        ds = cls(data_dir=data_dir)
        importers.import_parquet(ds, parquet_path)
        return ds


class AppSession:
    """Background Uvicorn server session for notebooks and Python scripts (`d7.launch_app`)."""

    def __init__(self, dataset: Dataset, host: str = "127.0.0.1", port: int = 8777):
        import uvicorn
        from .server.app import create_app

        self.dataset = dataset
        self.host = host
        self.port = port
        self.url = f"http://{host}:{port}"
        app = create_app(data_dir=dataset.data_dir, catalog=dataset.catalog, source=dataset.source)
        config = uvicorn.Config(app, host=host, port=port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True, name="data777-app")
        self._thread.start()
        # Wait briefly until socket is ready
        deadline = time.monotonic() + 5.0
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.02)

    def close(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=3.0)

    def wait(self) -> None:
        self._thread.join()


def launch_app(
    dataset_or_view: Dataset | DatasetView | None = None,
    *,
    data_dir: str | Path = "./devdata",
    host: str = "127.0.0.1",
    port: int = 8777,
) -> AppSession:
    """Launches the DATA777 WebGPU UI in a background thread (just like `fiftyone.launch_app`)."""
    if isinstance(dataset_or_view, Dataset):
        ds = dataset_or_view
    elif isinstance(dataset_or_view, DatasetView):
        ds = dataset_or_view.dataset
    else:
        ds = Dataset(data_dir=data_dir)
    return AppSession(ds, host=host, port=port)
