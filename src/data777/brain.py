"""FiftyOne Brain-inspired visual embeddings, uniqueness, near-duplicate detection, splits, and 2D projection."""

from __future__ import annotations

import io
import random
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from .filters import Filter, Selection
from .jobs import CancelToken, ProgressCallback
from .models import FieldDef

if TYPE_CHECKING:
    from .catalog.lance_store import LanceCatalog
    from .storage.source import StorageSource


BUILTIN_OPERATORS: list[dict[str, Any]] = [
    {
        "id": "compute_visual_embeddings",
        "name": "Compute Visual Embeddings",
        "category": "Brain & Similarity",
        "description": "Extracts 64-D spatial-color perceptual embeddings into Lance to unlock Find Similar & 2D Map.",
        "params": [
            {"name": "field", "label": "Embedding Field", "type": "string", "default": "visual_emb"},
        ],
    },
    {
        "id": "compute_uniqueness",
        "name": "Compute Uniqueness Score",
        "category": "Brain & Similarity",
        "description": "Scores each sample [0.0 – 1.0] by k-NN distance (FiftyOne Brain uniqueness) to surface outliers.",
        "params": [
            {"name": "embedding_field", "label": "Embedding Field", "type": "string", "default": "visual_emb"},
            {"name": "output_field", "label": "Scalar Output Field", "type": "string", "default": "uniqueness"},
        ],
    },
    {
        "id": "tag_near_duplicates",
        "name": "Detect & Tag Near-Duplicates",
        "category": "Curation & Quality",
        "description": "Finds near-identical images using cosine similarity and tags redundant copies as an undoable commit.",
        "params": [
            {"name": "embedding_field", "label": "Embedding Field", "type": "string", "default": "visual_emb"},
            {"name": "threshold", "label": "Cosine Threshold (0–1)", "type": "number", "default": 0.985},
            {"name": "tag", "label": "Duplicate Tag", "type": "string", "default": "near_duplicate"},
        ],
    },
    {
        "id": "random_split",
        "name": "Create Train / Val / Test Split",
        "category": "Dataset Organization",
        "description": "Deterministically tags dataset samples into train, val, and test splits.",
        "params": [
            {"name": "train_ratio", "label": "Train Ratio", "type": "number", "default": 0.8},
            {"name": "val_ratio", "label": "Val Ratio", "type": "number", "default": 0.1},
            {"name": "seed", "label": "Random Seed", "type": "number", "default": 42},
        ],
    },
    {
        "id": "generate_driving_demo",
        "name": "Generate 3D Autonomous Driving Demo Scene",
        "category": "3D & Multi-Sensor (Rerun)",
        "description": "Creates a synchronized 360° LiDAR + 3-Camera + 3D Cuboid sequence viewable in the embedded Rerun 3D viewer.",
        "params": [
            {"name": "num_frames", "label": "Timeline Frames", "type": "number", "default": 8},
        ],
    },
]


def _extract_perceptual_vector(raw_bytes: bytes) -> list[float]:
    """Computes a fast 64-D L2-normalized spatial + HSV color descriptor using Pillow & NumPy."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB")
        w, h = max(rgb.width, 1), max(rgb.height, 1)
        # 4x4 spatial RGB grid = 48 dims
        tiny = np.asarray(rgb.resize((4, 4), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
        spatial_feat = tiny.reshape(-1)  # 48

        # 14-bin HSV color & luminance histogram + 2 geometry features = 16 dims -> total 64 dims
        hsv = np.asarray(rgb.resize((32, 32), Image.Resampling.BILINEAR).convert("HSV"), dtype=np.float32) / 255.0
        h_hist, _ = np.histogram(hsv[:, :, 0], bins=6, range=(0.0, 1.0), density=False)
        s_hist, _ = np.histogram(hsv[:, :, 1], bins=4, range=(0.0, 1.0), density=False)
        v_hist, _ = np.histogram(hsv[:, :, 2], bins=4, range=(0.0, 1.0), density=False)
        hist_feat = np.concatenate([h_hist, s_hist, v_hist]).astype(np.float32) / (32.0 * 32.0)

        aspect = np.float32(np.tanh(np.log(w / h)))
        log_area = np.float32(np.tanh(np.log10(max(w * h, 1)) / 7.0))
        vec = np.concatenate([spatial_feat, hist_feat, [aspect, log_area]])

    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec = vec / norm
    return [float(x) for x in vec]


def compute_visual_embeddings(
    catalog: "LanceCatalog",
    source: "StorageSource",
    *,
    field: str = "visual_emb",
    cancel_token: CancelToken | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    ds = catalog.open_lance()
    if ds is None or ds.count_rows() == 0:
        return {"embedded": 0, "field": field}

    tbl = ds.to_table(columns=["id", "path", "media_type"])
    rows = tbl.to_pylist()
    total = len(rows)
    items: list[dict[str, Any]] = []

    if progress_cb:
        progress_cb(0, total)

    for idx, r in enumerate(rows, start=1):
        if cancel_token:
            cancel_token.raise_if_canceled()
        if r.get("media_type", "image") != "image":
            continue
        try:
            raw = source.read_bytes(str(r["path"]))
            vec = _extract_perceptual_vector(raw)
            items.append({"sample_id": int(r["id"]), "vector": vec})
        except Exception:
            continue
        if progress_cb and (idx % 20 == 0 or idx == total):
            progress_cb(idx, total)

    if items:
        catalog.upsert_embeddings(field, items)

    return {"embedded": len(items), "field": field, "dims": 64}


def _load_embeddings_matrix(
    catalog: "LanceCatalog",
    embedding_field: str,
    flt: Filter | None = None,
    at_commit: int | None = None,
) -> tuple[list[int], np.ndarray]:
    ds = catalog.open_lance(at_commit=at_commit)
    if ds is None or embedding_field not in ds.schema.names:
        raise ValueError(
            f"embedding field {embedding_field!r} not found — run 'Compute Visual Embeddings' first"
        )

    allowed_ids: set[int] | None = None
    if flt and flt.stages:
        from .catalog.duckdb_query import DuckDBQueryEngine

        allowed_ids = set(DuckDBQueryEngine(catalog).resolve_ids(ds, flt))

    tbl = ds.to_table(columns=["id", embedding_field])
    ids: list[int] = []
    vecs: list[list[float]] = []
    for row in tbl.to_pylist():
        sid = int(row["id"])
        if allowed_ids is not None and sid not in allowed_ids:
            continue
        v = row.get(embedding_field)
        if v is not None:
            ids.append(sid)
            vecs.append(v)

    if not ids:
        return [], np.zeros((0, 1), dtype=np.float32)

    # Sort deterministically by sample id
    order = np.argsort(ids)
    sorted_ids = [ids[i] for i in order]
    mat = np.asarray([vecs[i] for i in order], dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms > 1e-8, norms, 1.0)
    return sorted_ids, mat / norms


def compute_uniqueness(
    catalog: "LanceCatalog",
    *,
    embedding_field: str = "visual_emb",
    output_field: str = "uniqueness",
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    ids, norm_mat = _load_embeddings_matrix(catalog, embedding_field)
    n = len(ids)
    if n == 0:
        return {"scored": 0, "field": output_field}

    if output_field not in catalog.custom_fields_map():
        catalog.define_field(FieldDef(name=output_field, kind="scalar", type="float"))

    if n == 1:
        scores = np.array([1.0], dtype=np.float32)
    else:
        # Cosine distance matrix = 1 - (X @ X.T)
        sim = np.clip(norm_mat @ norm_mat.T, -1.0, 1.0)
        dist = 1.0 - sim
        np.fill_diagonal(dist, np.inf)
        k = min(3, n - 1)
        knn_dists = np.partition(dist, kth=k - 1, axis=1)[:, :k]
        raw_scores = knn_dists.mean(axis=1)
        hi = float(raw_scores.max())
        lo = float(raw_scores.min())
        if hi - lo > 1e-8:
            scores = (raw_scores - lo) / (hi - lo)
        else:
            scores = np.zeros(n, dtype=np.float32)

    patches = [{"sample_id": sid, "value": round(float(sc), 4)} for sid, sc in zip(ids, scores)]
    commit = catalog.apply_patch(output_field, patches, f"Compute uniqueness ({output_field})")
    if progress_cb:
        progress_cb(n, n)
    return {"scored": n, "field": output_field, "commit_id": commit.id}


def tag_near_duplicates(
    catalog: "LanceCatalog",
    *,
    embedding_field: str = "visual_emb",
    threshold: float = 0.985,
    tag: str = "near_duplicate",
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    ids, norm_mat = _load_embeddings_matrix(catalog, embedding_field)
    n = len(ids)
    if n < 2:
        return {"duplicates_found": 0, "tag": tag}

    sim = norm_mat @ norm_mat.T
    dup_ids: list[int] = []
    # Keep earliest ID in each cluster; mark subsequent near-identical samples as duplicates
    kept_mask = np.ones(n, dtype=bool)
    for i in range(n):
        if not kept_mask[i]:
            continue
        matches = np.where((sim[i, i + 1 :] >= threshold) & kept_mask[i + 1 :])[0] + (i + 1)
        for j in matches:
            kept_mask[j] = False
            dup_ids.append(ids[int(j)])

    commit = catalog.apply_set(
        Selection(mode="explicit", ids=dup_ids),
        "tags",
        "add",
        tag,
        f'Tag {len(dup_ids)} near-duplicates (>={threshold:.3f}) as "{tag}"',
        progress_cb=progress_cb,
    )
    return {"duplicates_found": len(dup_ids), "tag": tag, "commit_id": commit.id}


def random_split(
    catalog: "LanceCatalog",
    *,
    train_ratio: float = 0.8,
    val_ratio: float = 0.1,
    seed: int = 42,
) -> dict[str, Any]:
    ds = catalog.open_lance()
    if ds is None or ds.count_rows() == 0:
        return {"train": 0, "val": 0, "test": 0}

    all_ids = sorted(int(x) for x in ds.to_table(columns=["id"])["id"].to_pylist())
    rng = random.Random(int(seed))
    shuffled = list(all_ids)
    rng.shuffle(shuffled)

    n = len(shuffled)
    n_train = int(round(n * float(train_ratio)))
    n_val = int(round(n * float(val_ratio)))
    train_ids = shuffled[:n_train]
    val_ids = shuffled[n_train : n_train + n_val]
    test_ids = shuffled[n_train + n_val :]

    if train_ids:
        catalog.apply_set(Selection(mode="explicit", ids=train_ids), "tags", "add", "train", f"Split train ({len(train_ids)})")
    if val_ids:
        catalog.apply_set(Selection(mode="explicit", ids=val_ids), "tags", "add", "val", f"Split val ({len(val_ids)})")
    if test_ids:
        catalog.apply_set(Selection(mode="explicit", ids=test_ids), "tags", "add", "test", f"Split test ({len(test_ids)})")

    return {"train": len(train_ids), "val": len(val_ids), "test": len(test_ids)}


def project_embeddings_2d(
    catalog: "LanceCatalog",
    field: str,
    flt: Filter | None = None,
    at_commit: int | None = None,
    max_points: int = 5000,
) -> list[dict[str, Any]]:
    """Projects embeddings to 2D via centered SVD (PCA) for the interactive Embeddings Scatterplot."""
    ids, mat = _load_embeddings_matrix(catalog, field, flt=flt, at_commit=at_commit)
    n = len(ids)
    if n == 0:
        return []

    if n > max_points:
        step = max(1, n // max_points)
        ids = ids[::step][:max_points]
        mat = mat[::step][:max_points]
        n = len(ids)

    if n == 1:
        coords = np.array([[0.5, 0.5]], dtype=np.float32)
    elif mat.shape[1] == 1:
        x = mat[:, 0]
        x_norm = (x - x.min()) / max(float(x.max() - x.min()), 1e-8)
        coords = np.stack([x_norm, np.full_like(x_norm, 0.5)], axis=1)
    else:
        centered = mat - mat.mean(axis=0, keepdims=True)
        # Economy SVD: centered = U @ diag(S) @ Vt -> 2D PCA coordinates = U[:, :2] * S[:2]
        u, s, _ = np.linalg.svd(centered, full_matrices=False)
        if u.shape[1] >= 2:
            pts = u[:, :2] * s[:2]
        else:
            pts = np.column_stack([u[:, 0] * s[0], np.zeros(n, dtype=np.float32)])

        mins = pts.min(axis=0)
        spans = np.where((pts.max(axis=0) - mins) > 1e-8, pts.max(axis=0) - mins, 1.0)
        coords = (pts - mins) / spans

    # Fetch filenames, tags, and primary label class for rich point coloring & tooltips
    ds = catalog.open_lance(at_commit=at_commit)
    meta_map: dict[int, dict[str, Any]] = {}
    if ds is not None:
        label_fields = [k for k, v in catalog.custom_fields_map().items() if v.kind == "labels" and k in ds.schema.names]
        cols = ["id", "filename", "tags"] + label_fields
        id_sql = ", ".join(str(i) for i in ids)
        rows = ds.to_table(columns=cols, filter=f"id IN ({id_sql})").to_pylist()
        for r in rows:
            primary_label = None
            for lf in label_fields:
                vals = r.get(lf)
                if vals and len(vals) > 0 and isinstance(vals[0], dict):
                    primary_label = vals[0].get("label")
                    if primary_label:
                        break
            tags_list = list(r.get("tags") or [])
            meta_map[int(r["id"])] = {
                "filename": r.get("filename", ""),
                "tag": tags_list[0] if tags_list else None,
                "label": primary_label,
            }

    out: list[dict[str, Any]] = []
    for idx, sid in enumerate(ids):
        m = meta_map.get(sid, {})
        out.append(
            {
                "id": sid,
                "x": round(float(coords[idx, 0]), 4),
                "y": round(float(coords[idx, 1]), 4),
                "filename": m.get("filename", f"#{sid}"),
                "tag": m.get("tag"),
                "label": m.get("label"),
            }
        )
    return out


def run_builtin_operator(
    operator_id: str,
    params: dict[str, Any],
    catalog: "LanceCatalog",
    source: "StorageSource",
    cancel_token: CancelToken | None = None,
    progress_cb: ProgressCallback | None = None,
) -> Any:
    if operator_id == "compute_visual_embeddings":
        return compute_visual_embeddings(
            catalog,
            source,
            field=str(params.get("field") or "visual_emb"),
            cancel_token=cancel_token,
            progress_cb=progress_cb,
        )
    if operator_id == "compute_uniqueness":
        return compute_uniqueness(
            catalog,
            embedding_field=str(params.get("embedding_field") or "visual_emb"),
            output_field=str(params.get("output_field") or "uniqueness"),
            progress_cb=progress_cb,
        )
    if operator_id == "tag_near_duplicates":
        return tag_near_duplicates(
            catalog,
            embedding_field=str(params.get("embedding_field") or "visual_emb"),
            threshold=float(params.get("threshold", 0.985)),
            tag=str(params.get("tag") or "near_duplicate"),
            progress_cb=progress_cb,
        )
    if operator_id == "random_split":
        return random_split(
            catalog,
            train_ratio=float(params.get("train_ratio", 0.8)),
            val_ratio=float(params.get("val_ratio", 0.1)),
            seed=int(params.get("seed", 42)),
        )
    if operator_id == "generate_driving_demo":
        from .rerun_bridge import generate_autonomous_driving_demo

        return generate_autonomous_driving_demo(
            catalog,
            num_frames=max(1, min(int(params.get("num_frames", 8)), 60)),
        )
    raise KeyError(f"unknown built-in operator {operator_id!r}")
