"""Comprehensive tests for LanceCatalog (commits, O(1) restore undo, time-travel, vectors) and DuckDBQueryEngine."""

from __future__ import annotations

from pathlib import Path

import pytest

from data777 import (
    Dataset,
    Detection,
    F,
    FieldDef,
    Filter,
    NearField,
    Predicate,
    Selection,
    SortSpec,
    Stage,
)
from data777.catalog import (
    FieldConflictError,
    HeadMovedError,
    LanceCatalog,
    NoParentCommitError,
)


def _seed_catalog(tmp_path: Path) -> LanceCatalog:
    cat = LanceCatalog(data_dir=tmp_path)
    cat.add_samples(
        [
            {"id": 1, "path": "imgs/car1.jpg", "filename": "car1.jpg", "width": 1920, "height": 1080, "filesize": 50000, "format": "jpeg"},
            {"id": 2, "path": "imgs/car2.jpg", "filename": "car2.jpg", "width": 3840, "height": 2160, "filesize": 150000, "format": "jpeg"},
            {"id": 3, "path": "imgs/dog1.png", "filename": "dog1.png", "width": 800, "height": 600, "filesize": 20000, "format": "png"},
            {"id": 4, "path": "imgs/dog2.png", "filename": "dog2.png", "width": 1280, "height": 720, "filesize": 45000, "format": "png"},
        ]
    )
    return cat


def test_apply_set_delta_correctness(tmp_path: Path) -> None:
    cat = _seed_catalog(tmp_path)

    # 1. Add "cat" to 1, 2, 3 -> affected = 3
    c1 = cat.apply_set(Selection(mode="explicit", ids=[1, 2, 3]), "tags", "add", "cat", "add cat 1..3")
    assert c1.affected_count == 3

    # 2. Add "cat" to 2, 3, 4 (2 & 3 already have "cat") -> affected = 1 (only sample 4)
    c2 = cat.apply_set(Selection(mode="explicit", ids=[2, 3, 4]), "tags", "add", "cat", "add cat 2..4")
    assert c2.affected_count == 1

    tags = cat.tag_counts()
    assert len(tags) == 1 and tags[0].tag == "cat" and tags[0].count == 4

    # 3. Remove "cat" from 1, 2 -> affected = 2
    c3 = cat.apply_set(Selection(mode="explicit", ids=[1, 2]), "tags", "remove", "cat", "rm cat 1,2")
    assert c3.affected_count == 2

    # 4. Remove non-existent tag "bird" -> affected = 0
    c4 = cat.apply_set(Selection(mode="explicit", ids=[1, 2, 3, 4]), "tags", "remove", "bird", "rm bird")
    assert c4.affected_count == 0


def test_lance_undo_and_time_travel_across_tags_and_labels(tmp_path: Path) -> None:
    cat = _seed_catalog(tmp_path)
    cat.define_field(FieldDef(name="predictions", kind="labels", type="detection"))

    # Commit 1: Tag sample 1 with "cat"
    c1 = cat.apply_set(Selection(mode="explicit", ids=[1]), "tags", "add", "cat", "c1")
    # Commit 2: Patch bounding box detections onto sample 1 & 2
    c2 = cat.apply_patch(
        "predictions",
        [
            {"sample_id": 1, "value": [{"label": "car", "confidence": 0.92, "bbox": [0.1, 0.1, 0.5, 0.5]}]},
            {"sample_id": 2, "value": [{"label": "truck", "confidence": 0.45, "bbox": [0.2, 0.2, 0.4, 0.4]}]},
        ],
        "c2: add detections",
    )
    # Commit 3: Tag samples 2, 3 with "reviewed"
    c3 = cat.apply_set(Selection(mode="explicit", ids=[2, 3]), "tags", "add", "reviewed", "c3")

    assert cat.head() == c3.id

    # Time-travel query at Commit 1: predictions should not exist on sample 1 yet, and "reviewed" should not exist!
    at_c1_samples = cat.list_samples(at_commit=c1.id).items
    assert at_c1_samples[0].tags == ["cat"]
    assert at_c1_samples[0].labels == {}

    # Head conflict check
    with pytest.raises(HeadMovedError):
        cat.undo(expected_head=c1.id)

    # Undo c3 -> back to c2 (predictions still intact, "reviewed" gone!)
    assert cat.undo(expected_head=c3.id) == c2.id
    assert {t.tag: t.count for t in cat.tag_counts()} == {"cat": 1}
    head_samples = cat.list_samples().items
    assert len(head_samples[0].labels["predictions"]) == 1

    # Undo c2 -> back to c1 (predictions reverted via Lance O(1) restore!)
    assert cat.undo(expected_head=c2.id) == c1.id
    head_samples_after_c2_undo = cat.list_samples().items
    assert head_samples_after_c2_undo[0].labels == {}

    # Undo c1 -> back to initial clean state (HEAD is None)
    assert cat.undo(expected_head=c1.id) is None
    assert cat.head() is None
    assert cat.tag_counts() == []

    # Undo on empty history raises NoParentCommitError
    with pytest.raises(NoParentCommitError):
        cat.undo()


def test_duckdb_predicates_sampling_vectors_and_facets(tmp_path: Path) -> None:
    ds = Dataset(data_dir=tmp_path)
    ds.add_sample_field("predictions", kind="labels", field_type="detection")
    ds.add_samples(
        [
            {"id": 1, "path": "a.jpg", "width": 1920, "height": 1080, "filesize": 50000, "format": "jpeg", "tags": ["day", "urban"]},
            {"id": 2, "path": "b.jpg", "width": 3840, "height": 2160, "filesize": 120000, "format": "jpeg", "tags": ["night", "urban"]},
            {"id": 3, "path": "c.png", "width": 640, "height": 480, "filesize": 15000, "format": "png", "tags": ["day"]},
            {"id": 4, "path": "d.png", "width": 1280, "height": 720, "filesize": 35000, "format": "png", "tags": []},
        ]
    )
    ds.set_labels(
        "predictions",
        [
            {"sample_id": 1, "value": [Detection(label="car", confidence=0.95, bbox=(0.1, 0.2, 0.3, 0.4))]},
            {"sample_id": 2, "value": [Detection(label="car", confidence=0.40, bbox=(0.0, 0.0, 0.5, 0.5)), Detection(label="person", confidence=0.88, bbox=(0.5, 0.5, 0.2, 0.3))]},
        ],
    )

    # FiftyOne-style fluent expression filtering!
    high_conf_cars = ds.match(F("width") >= 1280).filter_labels(
        "predictions", (F("label") == "car") & (F("confidence") >= 0.8)
    )
    assert high_conf_cars.count() == 1
    first = high_conf_cars.first()
    assert first is not None and first.id == 1
    assert isinstance(first.labels["predictions"][0], Detection)

    # Deterministic seeded sampling
    draw1 = [s.id for s in ds.take(2, seed=42)]
    draw2 = [s.id for s in ds.take(2, seed=42)]
    assert len(draw1) == 2 and draw1 == draw2

    # Embeddings & similarity search via Lance native vector column
    ds.upsert_embeddings(
        "clip",
        [
            {"sample_id": 1, "vector": [1.0, 0.0, 0.0]},
            {"sample_id": 2, "vector": [0.9, 0.1, 0.0]},
            {"sample_id": 3, "vector": [0.0, 1.0, 0.0]},
            {"sample_id": 4, "vector": [0.0, 0.0, 1.0]},
        ],
    )
    sim_ids = [s.id for s in ds.sort_by_similarity("clip", [0.95, 0.05, 0.0])]
    assert sim_ids[:2] == [1, 2]

    # Conflicting embedding dimension rejected
    with pytest.raises(FieldConflictError):
        ds.upsert_embeddings("clip", [{"sample_id": 1, "vector": [1.0, 2.0]}])

    # DuckDB Facets (numeric histograms + nested label class counts)
    facets = {f.field: f for f in ds.facets()}
    assert "width" in facets and facets["width"].min == 640 and facets["width"].max == 3840
    assert "predictions" in facets
    label_counts = {b.value: b.count for b in (facets["predictions"].top_values or [])}
    assert label_counts == {"car": 2, "person": 1}
