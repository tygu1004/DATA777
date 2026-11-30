"""DATA777: Open-source multimodal ML dataset curation & visualization.

FiftyOne-style Python ergonomics powered by Lance, DuckDB, RustFS/S3, and WebGPU.
"""

from .client import APIError, Client, JobFailed, JobHandle, connect
from .dataset import AppSession, Dataset, DatasetView, launch_app
from .expressions import F, ViewExpression
from .filters import Filter, NearField, Predicate, Selection, SortSpec, Stage
from .models import (
    Classification,
    Commit,
    Cuboid3D,
    Detection,
    FacetBucket,
    FieldDef,
    FieldFacet,
    HistogramBin,
    Job,
    Keypoints,
    PatchItem,
    Progress,
    Sample,
    TagCount,
    TokenMeta,
    TokenSecret,
)
from .view import View

__version__ = "0.2.0"

__all__ = [
    "Dataset",
    "DatasetView",
    "F",
    "ViewExpression",
    "launch_app",
    "AppSession",
    "connect",
    "Client",
    "View",
    "JobHandle",
    "JobFailed",
    "APIError",
    "Filter",
    "Stage",
    "Predicate",
    "SortSpec",
    "NearField",
    "Selection",
    "Sample",
    "Commit",
    "PatchItem",
    "Job",
    "Progress",
    "FieldDef",
    "FieldFacet",
    "FacetBucket",
    "HistogramBin",
    "TagCount",
    "TokenMeta",
    "TokenSecret",
    "Classification",
    "Detection",
    "Keypoints",
    "Cuboid3D",
]
