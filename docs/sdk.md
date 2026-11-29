# data777 Python SDK

`data777` provides two unified modes sharing the exact same `FluentViewMixin` (`match`, `match_tags`, `filter_labels`, `sort_by`, `sort_by_similarity`, `take`, `export`, `to_pytorch`, `to_hf_dataset`):

1. **In-Process Mode (`Dataset` / `DatasetView`)**: Operates directly on a local or S3/RustFS `.lance` dataset using `pylance` + `duckdb` with zero HTTP serialization overhead — ideal for Jupyter notebooks, data preparation pipelines, and `d7.launch_app(ds)`.
2. **Remote Client Mode (`d7.connect(...)` -> `Client` / `View`)**: Speaks the HTTP API in [api.md](api.md) (`cursor` pagination, `at_commit` snapshot pinning, async `JobHandle` polling, and Bearer token auth) for shared team curation servers.

## Example

```python
import data777 as d7
from data777 import F

# Local / S3 direct Dataset
ds = d7.Dataset("./devdata")
ds.index_dir("./raw_images")

view = (
    ds.match(F("width") >= 1024)
    .match_tags(["reviewed"], mode="all")
    .filter_labels("predictions", (F("label") == "car") & (F("confidence") >= 0.75))
)

# Zero-Copy export for Label Studio S3 sync or Hugging Face streaming
view.export("label_studio", "./tasks.json", label_field="predictions", storage_prefix="s3://rustfs-bucket")
view.export("huggingface", "./metadata.jsonl", label_field="predictions", storage_prefix="s3://rustfs-bucket")

# Remote Team Server Client
client = d7.connect("http://localhost:8777", token="d777_...")
pinned = client.view(at_commit=client.head()).match_tags("train")
for sample in pinned:
    print(sample.id, sample.filename, sample.tags)
```
