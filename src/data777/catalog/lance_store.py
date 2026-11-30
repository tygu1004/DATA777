"""Lance-backed multimodal dataset catalog with native snapshot versioning & O(1) restore."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import lance
import pyarrow as pa

from ..filters import Filter, Selection
from ..jobs import CancelToken, ProgressCallback
from ..models import Commit, FieldDef, FieldFacet, PatchItem, Sample, TagCount
from ..storage.source import StorageSource, classify_media, probe_image_dimensions


class FieldConflictError(Exception):
    """Raised when defining a field with a conflicting type/kind."""


class NoParentCommitError(Exception):
    """Raised when trying to undo with no commits on HEAD."""


class HeadMovedError(Exception):
    """Raised when expected_head does not match current HEAD."""


@dataclass
class ListResult:
    items: list[Sample]
    next_cursor: str | None = None
    seed: int | None = None


BUILTIN_FIELDS: list[FieldDef] = [
    FieldDef(name="id", kind="scalar", type="int", builtin=True),
    FieldDef(name="path", kind="scalar", type="string", builtin=True),
    FieldDef(name="filename", kind="scalar", type="string", builtin=True),
    FieldDef(name="width", kind="scalar", type="int", builtin=True),
    FieldDef(name="height", kind="scalar", type="int", builtin=True),
    FieldDef(name="filesize", kind="scalar", type="int", builtin=True),
    FieldDef(name="format", kind="scalar", type="string", builtin=True),
    FieldDef(name="media_type", kind="scalar", type="string", builtin=True),
    FieldDef(name="parent_id", kind="scalar", type="int", builtin=True),
    FieldDef(name="group_id", kind="scalar", type="int", builtin=True),
    FieldDef(name="t", kind="scalar", type="float", builtin=True),
    FieldDef(name="slice", kind="scalar", type="string", builtin=True),
    FieldDef(name="duration", kind="scalar", type="float", builtin=True),
    FieldDef(name="fps", kind="scalar", type="float", builtin=True),
    FieldDef(name="tags", kind="tags", builtin=True),
]

BUILTIN_FIELD_MAP: dict[str, FieldDef] = {f.name: f for f in BUILTIN_FIELDS}

BASE_ARROW_FIELDS: list[pa.Field] = [
    pa.field("id", pa.int64()),
    pa.field("path", pa.string()),
    pa.field("filename", pa.string()),
    pa.field("width", pa.int32()),
    pa.field("height", pa.int32()),
    pa.field("filesize", pa.int64()),
    pa.field("format", pa.string()),
    pa.field("media_type", pa.string()),
    pa.field("parent_id", pa.int64()),
    pa.field("group_id", pa.int64()),
    pa.field("t", pa.float64()),
    pa.field("slice", pa.string()),
    pa.field("duration", pa.float64()),
    pa.field("fps", pa.float64()),
    pa.field("tags", pa.list_(pa.string())),
]


def field_def_to_arrow(f: FieldDef) -> pa.DataType:
    if f.kind == "scalar":
        t = (f.type or "string").lower()
        if t in ("int", "int64", "integer"):
            return pa.int64()
        if t in ("float", "float64", "double", "number"):
            return pa.float64()
        if t in ("bool", "boolean"):
            return pa.bool_()
        if t in ("string", "str", "text"):
            return pa.string()
        raise ValueError(f"unsupported scalar type {f.type!r}")

    if f.kind == "tags":
        return pa.list_(pa.string())

    if f.kind == "labels":
        t = (f.type or "detection").lower()
        if t == "classification":
            return pa.list_(
                pa.struct(
                    [
                        pa.field("label", pa.string()),
                        pa.field("confidence", pa.float32()),
                    ]
                )
            )
        if t == "detection":
            return pa.list_(
                pa.struct(
                    [
                        pa.field("label", pa.string()),
                        pa.field("confidence", pa.float32()),
                        pa.field("bbox", pa.list_(pa.float32(), 4)),
                    ]
                )
            )
        if t == "keypoints":
            return pa.list_(
                pa.struct(
                    [
                        pa.field("label", pa.string()),
                        pa.field("confidence", pa.float32()),
                        pa.field("points", pa.list_(pa.list_(pa.float32(), 2))),
                    ]
                )
            )
        if t == "cuboid_3d":
            return pa.list_(
                pa.struct(
                    [
                        pa.field("label", pa.string()),
                        pa.field("confidence", pa.float32()),
                        pa.field("center", pa.list_(pa.float32(), 3)),
                        pa.field("size", pa.list_(pa.float32(), 3)),
                        pa.field("yaw", pa.float32()),
                    ]
                )
            )
        raise ValueError(f"unsupported label type {f.type!r}")

    if f.kind == "embedding":
        if not f.dims or f.dims <= 0:
            raise ValueError("embedding field requires dims > 0")
        return pa.list_(pa.float32(), f.dims)

    raise ValueError(f"unsupported field kind {f.kind!r}")


def _sql_quote_str(val: str) -> str:
    escaped = val.replace("'", "''")
    return f"'{escaped}'"


class LanceCatalog:
    """Multimodal catalog backed by a Lance dataset + lightweight commit metadata."""

    def __init__(
        self,
        data_dir: str | Path,
        dataset_uri: str | None = None,
        storage_options: dict[str, str] | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.dataset_uri = dataset_uri or str(self.data_dir / "dataset.lance")
        self.storage_options = storage_options
        self._meta_path = self.data_dir / "catalog_meta.json"
        self._lock = threading.RLock()

        self._custom_fields: dict[str, FieldDef] = {}
        self._commits: list[dict[str, Any]] = []
        self._next_sample_id: int = 1
        self._next_commit_id: int = 1
        self._load_meta()

    # --- Metadata persistence ---

    def _load_meta(self) -> None:
        if not self._meta_path.exists():
            return
        raw = json.loads(self._meta_path.read_text(encoding="utf-8"))
        for fd in raw.get("custom_fields", []):
            f = FieldDef.model_validate(fd)
            self._custom_fields[f.name] = f
        self._commits = raw.get("commits", [])
        self._next_sample_id = int(raw.get("next_sample_id", 1))
        self._next_commit_id = int(raw.get("next_commit_id", 1))

    def _save_meta_locked(self) -> None:
        payload = {
            "custom_fields": [f.model_dump(exclude_none=True) for f in self._custom_fields.values()],
            "commits": self._commits,
            "next_sample_id": self._next_sample_id,
            "next_commit_id": self._next_commit_id,
        }
        tmp = self._meta_path.with_suffix(".tmp.json")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self._meta_path)

    def _full_arrow_schema(self) -> pa.Schema:
        fields = list(BASE_ARROW_FIELDS)
        for cf in self._custom_fields.values():
            fields.append(pa.field(cf.name, field_def_to_arrow(cf)))
        return pa.schema(fields)

    def _dataset_exists(self) -> bool:
        if "://" not in self.dataset_uri:
            return Path(self.dataset_uri).exists()
        try:
            lance.dataset(self.dataset_uri, storage_options=self.storage_options)
            return True
        except Exception:
            return False

    def open_lance(self, at_commit: int | None = None) -> lance.LanceDataset | None:
        if not self._dataset_exists():
            return None
        version: int | None = None
        if at_commit is not None:
            with self._lock:
                found = next((c for c in self._commits if c["id"] == at_commit), None)
                if found is None:
                    raise KeyError(f"commit {at_commit} not found")
                version = int(found["lance_version"])
        return lance.dataset(self.dataset_uri, version=version, storage_options=self.storage_options)

    def _ensure_lance_initialized_locked(self) -> lance.LanceDataset:
        if self._dataset_exists():
            return lance.dataset(self.dataset_uri, storage_options=self.storage_options)
        schema = self._full_arrow_schema()
        empty_arrays = [pa.array([], type=f.type) for f in schema]
        empty_tbl = pa.Table.from_arrays(empty_arrays, schema=schema)
        return lance.write_dataset(
            empty_tbl,
            self.dataset_uri,
            mode="create",
            storage_options=self.storage_options,
        )

    # --- Schema management ---

    def schema(self) -> list[FieldDef]:
        with self._lock:
            return list(BUILTIN_FIELDS) + list(self._custom_fields.values())

    def custom_fields_map(self) -> dict[str, FieldDef]:
        with self._lock:
            return dict(self._custom_fields)

    def define_field(self, field: FieldDef) -> FieldDef:
        if not field.name or not field.name.replace("_", "").isalnum():
            raise ValueError(f"invalid field name {field.name!r}")
        arrow_type = field_def_to_arrow(field)

        with self._lock:
            if field.name in BUILTIN_FIELD_MAP:
                existing = BUILTIN_FIELD_MAP[field.name]
                if existing.kind == field.kind:
                    return existing
                raise FieldConflictError(f"field {field.name!r} conflicts with built-in field")

            if field.name in self._custom_fields:
                existing = self._custom_fields[field.name]
                if (
                    existing.kind == field.kind
                    and existing.type == field.type
                    and existing.dims == field.dims
                    and existing.metric == field.metric
                ):
                    return existing
                raise FieldConflictError(f"field {field.name!r} already defined with different specification")

            if self._dataset_exists():
                ds = lance.dataset(self.dataset_uri, storage_options=self.storage_options)
                if field.name not in ds.schema.names:
                    ds.add_columns(pa.field(field.name, arrow_type))
                    # Update latest commit's lance_version if needed so schema stays visible on HEAD
                    new_ver = lance.dataset(self.dataset_uri, storage_options=self.storage_options).version
                    if self._commits:
                        self._commits[-1]["lance_version"] = new_ver

            self._custom_fields[field.name] = field
            self._save_meta_locked()
            return field

    # --- Sample ingestion & indexing ---

    def add_samples(self, items: list[dict[str, Any]]) -> int:
        """Directly appends structured sample dicts into the Lance dataset."""
        if not items:
            return 0
        with self._lock:
            schema = self._full_arrow_schema()
            columns: dict[str, list[Any]] = {f.name: [] for f in schema}

            for raw in items:
                sid = raw.get("id")
                if sid is None:
                    sid = self._next_sample_id
                    self._next_sample_id += 1
                else:
                    sid = int(sid)
                    if sid >= self._next_sample_id:
                        self._next_sample_id = sid + 1

                path = str(raw["path"])
                filename = str(raw.get("filename") or os.path.basename(path))
                columns["id"].append(sid)
                columns["path"].append(path)
                columns["filename"].append(filename)
                columns["width"].append(int(raw.get("width", 0)))
                columns["height"].append(int(raw.get("height", 0)))
                columns["filesize"].append(int(raw.get("filesize", 0)))
                columns["format"].append(str(raw.get("format", "jpeg")))
                columns["media_type"].append(str(raw.get("media_type", "image")))
                columns["parent_id"].append(int(raw.get("parent_id", 0)))
                columns["group_id"].append(int(raw.get("group_id", 0)))
                columns["t"].append(float(raw.get("t", 0.0)))
                columns["slice"].append(str(raw.get("slice", "")))
                columns["duration"].append(float(raw.get("duration", 0.0)))
                columns["fps"].append(float(raw.get("fps", 0.0)))
                columns["tags"].append(list(raw.get("tags") or []))

                labels_dict = raw.get("labels") or {}
                scalars_dict = raw.get("scalars") or {}
                for cf_name, cf in self._custom_fields.items():
                    if cf.kind == "labels":
                        val = raw.get(cf_name, labels_dict.get(cf_name))
                        columns[cf_name].append(_normalize_label_list(cf, val))
                    elif cf.kind == "scalar":
                        columns[cf_name].append(raw.get(cf_name, scalars_dict.get(cf_name)))
                    elif cf.kind == "embedding":
                        columns[cf_name].append(raw.get(cf_name))
                    else:
                        columns[cf_name].append(raw.get(cf_name))

            arrays = [pa.array(columns[f.name], type=f.type) for f in schema]
            tbl = pa.Table.from_arrays(arrays, schema=schema)
            mode = "append" if self._dataset_exists() else "create"
            lance.write_dataset(tbl, self.dataset_uri, mode=mode, storage_options=self.storage_options)
            self._save_meta_locked()
            return len(items)

    def index_media(
        self,
        root: str,
        source: StorageSource,
        cancel_token: CancelToken | None = None,
        progress_cb: ProgressCallback | None = None,
        batch_size: int = 250,
    ) -> dict[str, int]:
        existing_paths: set[str] = set()
        ds = self.open_lance()
        if ds is not None and ds.count_rows() > 0:
            con = duckdb.connect()
            existing_paths = {r[0] for r in con.execute("SELECT path FROM ds").fetchall()}

        discovered = list(source.walk(root))
        total = len(discovered)
        added = 0
        skipped = 0
        batch: list[dict[str, Any]] = []

        if progress_cb:
            progress_cb(0, total)

        for idx, (path, size) in enumerate(discovered, start=1):
            if cancel_token:
                cancel_token.raise_if_canceled()

            if path in existing_paths:
                skipped += 1
            else:
                classified = classify_media(path)
                if classified is not None:
                    media_type, fmt = classified
                    width, height = 0, 0
                    if media_type == "image":
                        try:
                            raw = source.read_bytes(path)
                            width, height = probe_image_dimensions(raw)
                        except Exception:
                            width, height = 0, 0
                    batch.append(
                        {
                            "path": path,
                            "filename": os.path.basename(path),
                            "width": width,
                            "height": height,
                            "filesize": size,
                            "format": fmt,
                            "media_type": media_type,
                        }
                    )
                    existing_paths.add(path)

            if len(batch) >= batch_size:
                added += self.add_samples(batch)
                batch.clear()

            if progress_cb and (idx % 25 == 0 or idx == total):
                progress_cb(idx, total)

        if batch:
            added += self.add_samples(batch)

        return {"indexed": added, "skipped": skipped, "total_scanned": total}

    # --- Commits & Version Control ---

    def head(self) -> int | None:
        with self._lock:
            if not self._commits:
                return None
            return int(self._commits[-1]["id"])

    def list_commits(self, offset: int = 0, limit: int = 50) -> list[Commit]:
        with self._lock:
            if not self._commits:
                return []
            head_id = self._commits[-1]["id"]
            reversed_commits = list(reversed(self._commits))[offset : offset + limit]
            return [
                Commit(
                    id=c["id"],
                    parent_id=c["parent_id"],
                    lance_version=c["lance_version"],
                    message=c["message"],
                    kind=c["kind"],
                    field=c["field"],
                    created_at=datetime.fromisoformat(c["created_at"]),
                    affected_count=c["affected_count"],
                    op_count=c["op_count"],
                    is_head=(c["id"] == head_id),
                )
                for c in reversed_commits
            ]

    def _record_commit_locked(
        self,
        *,
        before_version: int,
        after_version: int,
        message: str,
        kind: str,
        field: str,
        affected_count: int,
        op_count: int,
    ) -> Commit:
        commit_id = self._next_commit_id
        self._next_commit_id += 1
        parent_id = int(self._commits[-1]["id"]) if self._commits else None
        now = datetime.now(timezone.utc)
        entry = {
            "id": commit_id,
            "parent_id": parent_id,
            "before_lance_version": before_version,
            "lance_version": after_version,
            "message": message,
            "kind": kind,
            "field": field,
            "created_at": now.isoformat(),
            "affected_count": affected_count,
            "op_count": op_count,
        }
        self._commits.append(entry)
        self._save_meta_locked()
        return Commit(
            id=commit_id,
            parent_id=parent_id,
            lance_version=after_version,
            message=message,
            kind=kind,  # type: ignore[arg-type]
            field=field,
            created_at=now,
            affected_count=affected_count,
            op_count=op_count,
            is_head=True,
        )

    def apply_set(
        self,
        selection: Selection,
        field: str,
        op: str,
        value: str,
        message: str,
        progress_cb: ProgressCallback | None = None,
    ) -> Commit:
        if field != "tags":
            raise ValueError(f"set commits currently require field='tags', got {field!r}")
        if op not in ("add", "remove"):
            raise ValueError(f"op must be 'add' or 'remove', got {op!r}")
        if not value:
            raise ValueError("tag value must be non-empty")

        from .duckdb_query import DuckDBQueryEngine

        with self._lock:
            ds = self._ensure_lance_initialized_locked()
            before_ver = ds.version

            if selection.mode == "explicit":
                candidate_ids = sorted({int(i) for i in (selection.ids or [])})
            elif selection.mode == "filter":
                flt = (
                    Filter.model_validate(selection.filter)
                    if isinstance(selection.filter, dict)
                    else (selection.filter or Filter())
                )
                engine = DuckDBQueryEngine(self)
                candidate_ids = engine.resolve_ids(ds, flt)
                if selection.excluded:
                    excl = {int(x) for x in selection.excluded}
                    candidate_ids = [i for i in candidate_ids if i not in excl]
            else:
                raise ValueError(f"unknown selection mode {selection.mode!r}")

            if not candidate_ids:
                return self._record_commit_locked(
                    before_version=before_ver,
                    after_version=before_ver,
                    message=message,
                    kind="set",
                    field=field,
                    affected_count=0,
                    op_count=1,
                )

            id_list_sql = ", ".join(str(i) for i in candidate_ids)
            lit = _sql_quote_str(value)

            con = duckdb.connect()
            if op == "add":
                delta_rows = con.execute(
                    f"SELECT id FROM ds WHERE id IN ({id_list_sql}) AND NOT list_contains(COALESCE(tags, []), {lit})"
                ).fetchall()
                delta_ids = [int(r[0]) for r in delta_rows]
                affected = len(delta_ids)
                if affected > 0:
                    delta_sql = ", ".join(str(i) for i in delta_ids)
                    ds.update(
                        {"tags": f"array_append(COALESCE(tags, arrow_cast([], 'List(Utf8)')), {lit})"},
                        where=f"id IN ({delta_sql})",
                    )
            else:
                delta_rows = con.execute(
                    f"SELECT id FROM ds WHERE id IN ({id_list_sql}) AND list_contains(COALESCE(tags, []), {lit})"
                ).fetchall()
                delta_ids = [int(r[0]) for r in delta_rows]
                affected = len(delta_ids)
                if affected > 0:
                    delta_sql = ", ".join(str(i) for i in delta_ids)
                    ds.update(
                        {"tags": f"array_remove_all(tags, {lit})"},
                        where=f"id IN ({delta_sql})",
                    )

            after_ver = lance.dataset(self.dataset_uri, storage_options=self.storage_options).version
            if progress_cb:
                progress_cb(affected, affected)

            return self._record_commit_locked(
                before_version=before_ver,
                after_version=after_ver,
                message=message,
                kind="set",
                field=field,
                affected_count=affected,
                op_count=1,
            )

    def apply_patch(self, field: str, patches: list[PatchItem | dict[str, Any]], message: str) -> Commit:
        if not patches:
            raise ValueError("patches must be non-empty")

        with self._lock:
            if field not in self._custom_fields:
                raise ValueError(f"field {field!r} is not defined; define it via /api/schema/fields first")
            cf = self._custom_fields[field]
            arrow_type = field_def_to_arrow(cf)

            ds = self._ensure_lance_initialized_locked()
            before_ver = ds.version

            ids: list[int] = []
            vals: list[Any] = []
            for p in patches:
                item = p if isinstance(p, PatchItem) else PatchItem.model_validate(p)
                ids.append(int(item.sample_id))
                if cf.kind == "labels":
                    vals.append(_normalize_label_list(cf, item.value))
                else:
                    vals.append(item.value)

            patch_schema = pa.schema([pa.field("id", pa.int64()), pa.field(field, arrow_type)])
            patch_tbl = pa.Table.from_arrays(
                [pa.array(ids, type=pa.int64()), pa.array(vals, type=arrow_type)],
                schema=patch_schema,
            )
            ds.merge_insert("id").when_matched_update_all().execute(patch_tbl)
            after_ver = lance.dataset(self.dataset_uri, storage_options=self.storage_options).version

            return self._record_commit_locked(
                before_version=before_ver,
                after_version=after_ver,
                message=message,
                kind="patch",
                field=field,
                affected_count=len(set(ids)),
                op_count=len(ids),
            )

    def undo(self, expected_head: int | None = None) -> int | None:
        with self._lock:
            if not self._commits:
                raise NoParentCommitError("no parent commit to undo to")
            current_head = self._commits[-1]
            if expected_head is not None and int(expected_head) != int(current_head["id"]):
                raise HeadMovedError(
                    f"HEAD moved: expected {expected_head}, current is {current_head['id']}"
                )

            target_lance_ver = int(current_head["before_lance_version"])
            if self._dataset_exists():
                cur_ds = lance.dataset(self.dataset_uri, storage_options=self.storage_options)
                if cur_ds.version != target_lance_ver:
                    lance.dataset(
                        self.dataset_uri,
                        version=target_lance_ver,
                        storage_options=self.storage_options,
                    ).restore()

            self._commits.pop()
            new_head_id = int(self._commits[-1]["id"]) if self._commits else None
            self._save_meta_locked()
            return new_head_id

    # --- Embeddings & Vector Search ---

    def upsert_embeddings(self, field: str, items: list[dict[str, Any]]) -> None:
        if not items:
            return
        first_vec = items[0]["vector"]
        dims = len(first_vec)
        if dims == 0:
            raise ValueError("embedding vector cannot be empty")

        with self._lock:
            if field not in self._custom_fields:
                self.define_field(FieldDef(name=field, kind="embedding", dims=dims, metric="cosine"))
            cf = self._custom_fields[field]
            if cf.kind != "embedding" or cf.dims != dims:
                raise FieldConflictError(
                    f"field {field!r} expects embedding dims={cf.dims}, got dims={dims}"
                )

            ds = self._ensure_lance_initialized_locked()
            ids = [int(it["sample_id"]) for it in items]
            vecs = [[float(x) for x in it["vector"]] for it in items]
            emb_type = pa.list_(pa.float32(), dims)
            patch_tbl = pa.Table.from_arrays(
                [pa.array(ids, type=pa.int64()), pa.array(vecs, type=emb_type)],
                schema=pa.schema([pa.field("id", pa.int64()), pa.field(field, emb_type)]),
            )
            ds.merge_insert("id").when_matched_update_all().execute(patch_tbl)
            new_ver = lance.dataset(self.dataset_uri, storage_options=self.storage_options).version
            if self._commits:
                self._commits[-1]["lance_version"] = new_ver
                self._save_meta_locked()

    def get_embedding(self, field: str, sample_id: int, at_commit: int | None = None) -> list[float]:
        ds = self.open_lance(at_commit=at_commit)
        if ds is None or field not in ds.schema.names:
            raise KeyError(f"embedding field {field!r} not found")
        tbl = ds.to_table(columns=["id", field], filter=f"id = {int(sample_id)}")
        if tbl.num_rows == 0:
            raise KeyError(f"sample {sample_id} not found")
        vec = tbl[field][0].as_py()
        if vec is None:
            raise KeyError(f"sample {sample_id} has no embedding in {field!r}")
        return [float(x) for x in vec]

    # --- Sample Reads & Facet Queries (delegated to DuckDBQueryEngine) ---

    def get_sample_path(self, sample_id: int) -> str:
        ds = self.open_lance()
        if ds is None:
            raise KeyError(f"sample {sample_id} not found")
        tbl = ds.to_table(columns=["path"], filter=f"id = {int(sample_id)}")
        if tbl.num_rows == 0:
            raise KeyError(f"sample {sample_id} not found")
        return str(tbl["path"][0].as_py())

    def list_samples(
        self,
        flt: Filter | None = None,
        offset: int = 0,
        limit: int = 200,
        cursor: str | None = None,
        at_commit: int | None = None,
    ) -> ListResult:
        from .duckdb_query import DuckDBQueryEngine

        ds = self.open_lance(at_commit=at_commit)
        if ds is None:
            return ListResult(items=[])
        return DuckDBQueryEngine(self).list_samples(
            ds, flt or Filter(), offset=offset, limit=limit, cursor=cursor
        )

    def count_samples(self, flt: Filter | None = None, at_commit: int | None = None) -> int:
        from .duckdb_query import DuckDBQueryEngine

        ds = self.open_lance(at_commit=at_commit)
        if ds is None:
            return 0
        return DuckDBQueryEngine(self).count_samples(ds, flt or Filter())

    def tag_counts(self, flt: Filter | None = None, at_commit: int | None = None) -> list[TagCount]:
        from .duckdb_query import DuckDBQueryEngine

        ds = self.open_lance(at_commit=at_commit)
        if ds is None:
            return []
        return DuckDBQueryEngine(self).tag_counts(ds, flt or Filter())

    def facets(self, flt: Filter | None = None, at_commit: int | None = None) -> list[FieldFacet]:
        from .duckdb_query import DuckDBQueryEngine

        ds = self.open_lance(at_commit=at_commit)
        if ds is None:
            return []
        return DuckDBQueryEngine(self).facets(ds, flt or Filter())

    def list_slices(self, at_commit: int | None = None) -> list[dict[str, Any]]:
        """Returns distinct non-empty multi-sensor slice names and their sample counts."""
        ds = self.open_lance(at_commit=at_commit)
        if ds is None or ds.count_rows() == 0:
            return []
        con = duckdb.connect()
        con.register("lance_ds", ds)
        rows = con.execute(
            "SELECT slice, COUNT(*) AS cnt FROM lance_ds WHERE slice IS NOT NULL AND slice != '' GROUP BY slice ORDER BY slice ASC"
        ).fetchall()
        return [{"slice": str(r[0]), "count": int(r[1])} for r in rows]

    def get_sample(self, sample_id: int, at_commit: int | None = None) -> Sample:
        from ..filters import Predicate, Stage

        flt = Filter(stages=[Stage(type="match", match=[Predicate(field="id", op="eq", value=int(sample_id))])])
        res = self.list_samples(flt, offset=0, limit=1, at_commit=at_commit)
        if not res.items:
            raise KeyError(f"sample {sample_id} not found")
        return res.items[0]

    def get_group_samples(self, group_id: int, at_commit: int | None = None) -> list[Sample]:
        from ..filters import Predicate, SortSpec, Stage

        flt = Filter(
            stages=[
                Stage(type="match", match=[Predicate(field="group_id", op="eq", value=int(group_id))]),
                Stage(type="sort", sort=SortSpec(field="t", dir="asc")),
            ]
        )
        return self.list_samples(flt, offset=0, limit=1000, at_commit=at_commit).items


def _normalize_label_list(cf: FieldDef, raw_val: Any) -> list[dict[str, Any]] | None:
    if raw_val is None:
        return None
    items = raw_val if isinstance(raw_val, list) else [raw_val]
    out: list[dict[str, Any]] = []
    ltype = (cf.type or "detection").lower()
    for item in items:
        d = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        if ltype == "classification":
            out.append(
                {
                    "label": str(d["label"]),
                    "confidence": float(d["confidence"]) if d.get("confidence") is not None else None,
                }
            )
        elif ltype == "detection":
            bbox = [float(x) for x in d["bbox"]]
            if len(bbox) != 4:
                raise ValueError("detection bbox must have 4 floats [x, y, w, h]")
            out.append(
                {
                    "label": str(d["label"]),
                    "confidence": float(d["confidence"]) if d.get("confidence") is not None else None,
                    "bbox": bbox,
                }
            )
        elif ltype == "keypoints":
            pts = [[float(px), float(py)] for px, py in d["points"]]
            out.append(
                {
                    "label": str(d["label"]),
                    "confidence": float(d["confidence"]) if d.get("confidence") is not None else None,
                    "points": pts,
                }
            )
        elif ltype == "cuboid_3d":
            center = [float(x) for x in d["center"]]
            size = [float(x) for x in d["size"]]
            if len(center) != 3 or len(size) != 3:
                raise ValueError("cuboid_3d requires 3D center [x,y,z] and size [l,w,h]")
            out.append(
                {
                    "label": str(d["label"]),
                    "confidence": float(d["confidence"]) if d.get("confidence") is not None else None,
                    "center": center,
                    "size": size,
                    "yaw": float(d.get("yaw", 0.0)),
                }
            )
    return out
