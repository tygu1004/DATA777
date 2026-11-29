"""Zero-Copy DuckDB query & FiftyOne-style facet/histogram engine over Lance datasets."""

from __future__ import annotations

import base64
import json
import secrets
from typing import TYPE_CHECKING, Any

import duckdb
import lance

from ..filters import Filter, NearField, Predicate, Stage
from ..models import (
    FacetBucket,
    FieldDef,
    FieldFacet,
    HistogramBin,
    Sample,
    TagCount,
)
from .lance_store import BUILTIN_FIELD_MAP, ListResult

if TYPE_CHECKING:
    from .lance_store import LanceCatalog


def _quote_ident(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _sql_literal(val: Any) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return repr(val)
    if isinstance(val, str):
        escaped = val.replace("'", "''")
        return f"'{escaped}'"
    if isinstance(val, (list, tuple)):
        inner = ", ".join(_sql_literal(x) for x in val)
        return f"[{inner}]"
    escaped = str(val).replace("'", "''")
    return f"'{escaped}'"


def _encode_offset_cursor(offset: int) -> str:
    raw = json.dumps({"o": offset}).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_offset_cursor(cursor: str) -> int:
    padding = "=" * (-len(cursor) % 4)
    raw = base64.urlsafe_b64decode(cursor + padding)
    return int(json.loads(raw.decode("utf-8"))["o"])


class DuckDBQueryEngine:
    def __init__(self, catalog: "LanceCatalog"):
        self.catalog = catalog
        self._schema_map: dict[str, FieldDef] = {
            **BUILTIN_FIELD_MAP,
            **catalog.custom_fields_map(),
        }

    def _compile_predicate(self, pred: Predicate, struct_var: str | None = None) -> str:
        field_name = pred.field
        op = pred.op.lower()
        val = pred.value

        if struct_var is not None:
            col_expr = f"{struct_var}.{_quote_ident(field_name)}"
            field_def = FieldDef(name=field_name, kind="scalar")
        else:
            if "." in field_name:
                parent, sub = field_name.split(".", 1)
                parent_def = self._schema_map.get(parent)
                if parent_def and parent_def.kind == "labels":
                    sub_pred = Predicate(field=sub, op=op, value=val)
                    inner = self._compile_predicate(sub_pred, struct_var="x")
                    return f"len(list_filter(COALESCE({_quote_ident(parent)}, []), lambda x: {inner})) > 0"
            if field_name not in self._schema_map:
                raise ValueError(f"unknown field {field_name!r}")
            field_def = self._schema_map[field_name]
            col_expr = _quote_ident(field_name)

        if field_def.kind == "tags":
            if op == "all":
                items = val if isinstance(val, list) else [val]
                if not items:
                    return "TRUE"
                return f"list_has_all(COALESCE({col_expr}, []), {_sql_literal([str(x) for x in items])})"
            if op == "any":
                items = val if isinstance(val, list) else [val]
                if not items:
                    return "FALSE"
                return f"list_has_any(COALESCE({col_expr}, []), {_sql_literal([str(x) for x in items])})"
            if op == "none":
                items = val if isinstance(val, list) else [val]
                if not items:
                    return "TRUE"
                return f"NOT list_has_any(COALESCE({col_expr}, []), {_sql_literal([str(x) for x in items])})"
            if op == "empty":
                want_empty = bool(val) if val is not None else True
                return f"len(COALESCE({col_expr}, [])) = 0" if want_empty else f"len(COALESCE({col_expr}, [])) > 0"
            raise ValueError(f"unsupported tags op {op!r}")

        if field_def.kind == "labels":
            if op == "empty":
                want_empty = bool(val) if val is not None else True
                return f"len(COALESCE({col_expr}, [])) = 0" if want_empty else f"len(COALESCE({col_expr}, [])) > 0"
            if op == "elem_match":
                sub_preds_raw = val if isinstance(val, list) else (val.get("match") if isinstance(val, dict) else [val])
                sub_conds = [
                    self._compile_predicate(
                        p if isinstance(p, Predicate) else Predicate.model_validate(p),
                        struct_var="x",
                    )
                    for p in (sub_preds_raw or [])
                ]
                if not sub_conds:
                    return f"len(COALESCE({col_expr}, [])) > 0"
                joined = " AND ".join(sub_conds)
                return f"len(list_filter(COALESCE({col_expr}, []), lambda x: {joined})) > 0"
            raise ValueError(f"unsupported labels op {op!r}")

        # Scalar predicates
        if op in ("eq", "="):
            if val is None:
                return f"{col_expr} IS NULL"
            return f"{col_expr} = {_sql_literal(val)}"
        if op in ("neq", "!="):
            if val is None:
                return f"{col_expr} IS NOT NULL"
            return f"{col_expr} != {_sql_literal(val)}"
        if op in ("gt", ">"):
            return f"{col_expr} > {_sql_literal(val)}"
        if op in ("gte", ">="):
            return f"{col_expr} >= {_sql_literal(val)}"
        if op in ("lt", "<"):
            return f"{col_expr} < {_sql_literal(val)}"
        if op in ("lte", "<="):
            return f"{col_expr} <= {_sql_literal(val)}"
        if op == "in":
            items = list(val) if isinstance(val, (list, tuple, set)) else [val]
            if not items:
                return "FALSE"
            in_list = ", ".join(_sql_literal(x) for x in items)
            return f"{col_expr} IN ({in_list})"
        if op == "not_in":
            items = list(val) if isinstance(val, (list, tuple, set)) else [val]
            if not items:
                return "TRUE"
            in_list = ", ".join(_sql_literal(x) for x in items)
            return f"{col_expr} NOT IN ({in_list})"
        if op == "contains":
            return f"contains(CAST({col_expr} AS VARCHAR), {_sql_literal(str(val))})"

        raise ValueError(f"unsupported predicate op {op!r} on field {field_name!r}")

    def _resolve_near_vector(self, ds: lance.LanceDataset, near: NearField) -> tuple[str, list[float], str]:
        field_name = near.field
        cf = self._schema_map.get(field_name)
        if not cf or cf.kind != "embedding":
            raise ValueError(f"field {field_name!r} is not an embedding field")
        metric = (cf.metric or "cosine").lower()

        if near.vector is not None:
            return field_name, [float(x) for x in near.vector], metric

        if near.sample_id is not None:
            tbl = ds.to_table(columns=["id", field_name], filter=f"id = {int(near.sample_id)}")
            if tbl.num_rows == 0:
                raise KeyError(f"sample {near.sample_id} not found")
            vec = tbl[field_name][0].as_py()
            if vec is None:
                raise KeyError(f"sample {near.sample_id} has no embedding in {field_name!r}")
            return field_name, [float(x) for x in vec], metric

        raise ValueError("near requires either vector or sample_id")

    def _build_pipeline_sql(
        self,
        ds: lance.LanceDataset,
        flt: Filter,
        select_cols: list[str],
    ) -> tuple[str, int | None, Any]:
        """Builds a chained DuckDB CTE pipeline over `ds` (or `near_tbl` when vector search is active)."""
        # Check if any stage uses vector similarity (`sort.near` or `match` with op=='near')
        near_spec: NearField | None = None
        for st in flt.stages:
            if st.type == "sort" and st.sort and st.sort.near:
                near_spec = st.sort.near
            elif st.type == "match" and st.match:
                for p in st.match:
                    if p.op == "near":
                        val = p.value if isinstance(p.value, dict) else {}
                        near_spec = NearField(
                            field=p.field,
                            sample_id=val.get("sample_id"),
                            vector=val.get("vector"),
                        )

        near_arrow_tbl = None
        base_rel = "lance_ds"
        has_distance = False

        if near_spec is not None:
            emb_field, q_vec, metric = self._resolve_near_vector(ds, near_spec)
            total_rows = max(ds.count_rows(), 1)
            # Fetch non-embedding columns + _distance directly from Lance ANN/flat search
            proj_cols = [c for c in ds.schema.names if self._schema_map.get(c, FieldDef(name=c, kind="scalar")).kind != "embedding"]
            near_arrow_tbl = ds.to_table(
                columns=proj_cols,
                nearest={
                    "column": emb_field,
                    "q": q_vec,
                    "k": total_rows,
                    "metric": metric,
                },
            )
            base_rel = "near_tbl"
            has_distance = True

        ctes: list[str] = []
        current_rel = base_rel
        chosen_seed: int | None = None
        explicit_order = False

        for idx, stage in enumerate(flt.stages):
            step_name = f"step_{idx}"
            if stage.type == "match":
                preds = [p for p in (stage.match or []) if p.op != "near"]
                if not preds:
                    continue
                conds = [self._compile_predicate(p) for p in preds]
                where_sql = " AND ".join(conds)
                ctes.append(f"{step_name} AS (SELECT * FROM {current_rel} WHERE {where_sql})")
                current_rel = step_name

            elif stage.type == "sort" and stage.sort:
                explicit_order = True
                if stage.sort.near:
                    ctes.append(f"{step_name} AS (SELECT * FROM {current_rel} ORDER BY _distance ASC, id ASC)")
                elif stage.sort.field:
                    sfield = stage.sort.field
                    if sfield not in self._schema_map:
                        raise ValueError(f"unknown sort field {sfield!r}")
                    direction = "DESC" if (stage.sort.dir or "asc").lower() == "desc" else "ASC"
                    ctes.append(
                        f"{step_name} AS (SELECT * FROM {current_rel} ORDER BY {_quote_ident(sfield)} {direction} NULLS LAST, id ASC)"
                    )
                else:
                    continue
                current_rel = step_name

            elif stage.type == "sample":
                explicit_order = True
                size = max(0, int(stage.size or 100))
                seed = stage.seed if stage.seed is not None else secrets.randbits(31)
                chosen_seed = seed
                ctes.append(
                    f"{step_name} AS (SELECT * FROM {current_rel} ORDER BY hash(id * 1000003 + {int(seed)}) LIMIT {size})"
                )
                current_rel = step_name

            elif stage.type == "rollup":
                by_col = stage.by or "parent_id"
                if by_col not in ("parent_id", "group_id"):
                    raise ValueError(f"unsupported rollup column {by_col!r}")
                ctes.append(
                    f"{step_name} AS ("
                    f"SELECT * EXCLUDE (_rn) FROM ("
                    f"SELECT *, ROW_NUMBER() OVER (PARTITION BY CASE WHEN {_quote_ident(by_col)} = 0 THEN -id ELSE {_quote_ident(by_col)} END ORDER BY t ASC, id ASC) AS _rn "
                    f"FROM {current_rel}"
                    f") WHERE _rn = 1)"
                )
                current_rel = step_name

        proj = ", ".join(_quote_ident(c) for c in select_cols)
        if not explicit_order:
            order_tail = " ORDER BY _distance ASC, id ASC" if has_distance else " ORDER BY id ASC"
        else:
            order_tail = ""

        with_prefix = f"WITH {', '.join(ctes)} " if ctes else ""
        final_sql = f"{with_prefix}SELECT {proj} FROM {current_rel}{order_tail}"
        return final_sql, chosen_seed, near_arrow_tbl

    def _non_embedding_columns(self, ds: lance.LanceDataset) -> list[str]:
        cols: list[str] = []
        for name in ds.schema.names:
            fd = self._schema_map.get(name)
            if fd and fd.kind == "embedding":
                continue
            cols.append(name)
        return cols

    def resolve_ids(self, ds: lance.LanceDataset, flt: Filter) -> list[int]:
        if ds.count_rows() == 0:
            return []
        sql, _, near_tbl = self._build_pipeline_sql(ds, flt, ["id"])
        con = duckdb.connect()
        con.register("lance_ds", ds)
        if near_tbl is not None:
            con.register("near_tbl", near_tbl)
        rows = con.execute(sql).fetchall()
        return [int(r[0]) for r in rows]

    def count_samples(self, ds: lance.LanceDataset, flt: Filter) -> int:
        if ds.count_rows() == 0:
            return 0
        if not flt.stages:
            return int(ds.count_rows())
        sql, _, near_tbl = self._build_pipeline_sql(ds, flt, ["id"])
        con = duckdb.connect()
        con.register("lance_ds", ds)
        if near_tbl is not None:
            con.register("near_tbl", near_tbl)
        row = con.execute(f"SELECT COUNT(*) FROM ({sql}) AS _cnt").fetchone()
        return int(row[0]) if row else 0

    def list_samples(
        self,
        ds: lance.LanceDataset,
        flt: Filter,
        offset: int = 0,
        limit: int = 200,
        cursor: str | None = None,
    ) -> ListResult:
        if ds.count_rows() == 0:
            return ListResult(items=[])

        limit = max(1, min(int(limit), 1000))
        effective_offset = _decode_offset_cursor(cursor) if cursor else max(0, int(offset))

        select_cols = self._non_embedding_columns(ds)
        sql, chosen_seed, near_tbl = self._build_pipeline_sql(ds, flt, select_cols)
        # Fetch limit + 1 to detect whether next_cursor exists without a second query
        paged_sql = f"{sql} LIMIT {limit + 1} OFFSET {effective_offset}"

        con = duckdb.connect()
        con.register("lance_ds", ds)
        if near_tbl is not None:
            con.register("near_tbl", near_tbl)
        arrow_res = con.sql(paged_sql).to_arrow_table()
        rows = arrow_res.to_pylist()

        has_more = len(rows) > limit
        if has_more:
            rows = rows[:limit]
        next_cursor = _encode_offset_cursor(effective_offset + limit) if has_more else None

        custom_fields = self.catalog.custom_fields_map()
        samples: list[Sample] = []
        for r in rows:
            labels: dict[str, list[Any]] = {}
            scalars: dict[str, Any] = {}
            for cf_name, cf in custom_fields.items():
                val = r.get(cf_name)
                if cf.kind == "labels" and val is not None:
                    labels[cf_name] = val
                elif cf.kind == "scalar" and val is not None:
                    scalars[cf_name] = val

            samples.append(
                Sample(
                    id=int(r["id"]),
                    path=str(r["path"] or ""),
                    filename=str(r["filename"] or ""),
                    width=int(r["width"] or 0),
                    height=int(r["height"] or 0),
                    filesize=int(r["filesize"] or 0),
                    format=str(r["format"] or ""),
                    media_type=str(r["media_type"] or "image"),
                    parent_id=int(r["parent_id"] or 0),
                    group_id=int(r["group_id"] or 0),
                    t=float(r["t"] or 0.0),
                    slice=str(r["slice"] or ""),
                    duration=float(r["duration"] or 0.0),
                    fps=float(r["fps"] or 0.0),
                    tags=list(r["tags"] or []),
                    labels=labels,
                    scalars=scalars,
                )
            )

        return ListResult(items=samples, next_cursor=next_cursor, seed=chosen_seed)

    def tag_counts(self, ds: lance.LanceDataset, flt: Filter) -> list[TagCount]:
        if ds.count_rows() == 0:
            return []
        sql, _, near_tbl = self._build_pipeline_sql(ds, flt, ["tags"])
        agg_sql = (
            f"SELECT tag, COUNT(*) AS cnt FROM ("
            f"SELECT UNNEST(tags) AS tag FROM ({sql}) WHERE len(COALESCE(tags, [])) > 0"
            f") GROUP BY tag ORDER BY cnt DESC, tag ASC"
        )
        con = duckdb.connect()
        con.register("lance_ds", ds)
        if near_tbl is not None:
            con.register("near_tbl", near_tbl)
        rows = con.execute(agg_sql).fetchall()
        return [TagCount(tag=str(r[0]), count=int(r[1])) for r in rows]

    def facets(self, ds: lance.LanceDataset, flt: Filter, num_bins: int = 12) -> list[FieldFacet]:
        """Computes FiftyOne-style sidebar histograms and categorical distributions via DuckDB."""
        if ds.count_rows() == 0:
            return []

        target_fields: list[FieldDef] = [
            FieldDef(name="width", kind="scalar", type="int", builtin=True),
            FieldDef(name="height", kind="scalar", type="int", builtin=True),
            FieldDef(name="filesize", kind="scalar", type="int", builtin=True),
            FieldDef(name="format", kind="scalar", type="string", builtin=True),
            FieldDef(name="media_type", kind="scalar", type="string", builtin=True),
        ]
        for cf in self.catalog.custom_fields_map().values():
            if cf.kind in ("scalar", "labels"):
                target_fields.append(cf)

        select_cols = list({f.name for f in target_fields if f.name in ds.schema.names})
        if not select_cols:
            return []

        base_sql, _, near_tbl = self._build_pipeline_sql(ds, flt, select_cols)
        con = duckdb.connect()
        con.register("lance_ds", ds)
        if near_tbl is not None:
            con.register("near_tbl", near_tbl)

        # Materialize filtered projection once in Arrow RAM for sub-millisecond multi-field facets
        filtered_tbl = con.sql(base_sql).to_arrow_table()
        if filtered_tbl.num_rows == 0:
            return []
        con.register("filtered_view", filtered_tbl)

        results: list[FieldFacet] = []
        for fd in target_fields:
            if fd.name not in filtered_tbl.schema.names:
                continue
            qcol = _quote_ident(fd.name)

            if fd.kind == "scalar" and (fd.type or "").lower() in ("int", "int64", "float", "float64", "number"):
                mm = con.execute(f"SELECT MIN({qcol}), MAX({qcol}) FROM filtered_view WHERE {qcol} IS NOT NULL").fetchone()
                if not mm or mm[0] is None or mm[1] is None:
                    continue
                lo, hi = float(mm[0]), float(mm[1])
                if lo == hi:
                    cnt = con.execute(f"SELECT COUNT(*) FROM filtered_view WHERE {qcol} IS NOT NULL").fetchone()[0]
                    bins = [HistogramBin(low=lo, high=hi, count=int(cnt))]
                else:
                    step = (hi - lo) / num_bins
                    bucket_rows = con.execute(
                        f"""
                        SELECT
                            LEAST(GREATEST(CAST(FLOOR(({qcol} - {lo}) / {step}) AS INTEGER), 0), {num_bins - 1}) AS b,
                            COUNT(*) AS cnt
                        FROM filtered_view
                        WHERE {qcol} IS NOT NULL
                        GROUP BY b
                        ORDER BY b ASC
                        """
                    ).fetchall()
                    counts_map = {int(r[0]): int(r[1]) for r in bucket_rows}
                    bins = [
                        HistogramBin(
                            low=round(lo + i * step, 4),
                            high=round(lo + (i + 1) * step, 4),
                            count=counts_map.get(i, 0),
                        )
                        for i in range(num_bins)
                    ]
                results.append(FieldFacet(field=fd.name, kind="numeric", min=lo, max=hi, bins=bins))

            elif fd.kind == "scalar":
                top_rows = con.execute(
                    f"""
                    SELECT CAST({qcol} AS VARCHAR) AS v, COUNT(*) AS cnt
                    FROM filtered_view
                    WHERE {qcol} IS NOT NULL AND CAST({qcol} AS VARCHAR) != ''
                    GROUP BY v
                    ORDER BY cnt DESC, v ASC
                    LIMIT 25
                    """
                ).fetchall()
                if top_rows:
                    results.append(
                        FieldFacet(
                            field=fd.name,
                            kind="categorical",
                            top_values=[FacetBucket(value=str(r[0]), count=int(r[1])) for r in top_rows],
                        )
                    )

            elif fd.kind == "labels":
                top_rows = con.execute(
                    f"""
                    SELECT item.label AS lbl, COUNT(*) AS cnt
                    FROM (SELECT UNNEST({qcol}) AS item FROM filtered_view WHERE len(COALESCE({qcol}, [])) > 0)
                    WHERE item.label IS NOT NULL
                    GROUP BY lbl
                    ORDER BY cnt DESC, lbl ASC
                    LIMIT 50
                    """
                ).fetchall()
                results.append(
                    FieldFacet(
                        field=fd.name,
                        kind=f"labels:{fd.type or 'detection'}",
                        top_values=[FacetBucket(value=str(r[0]), count=int(r[1])) for r in top_rows],
                    )
                )

        return results
