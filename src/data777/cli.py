"""CLI entrypoint for `data777` (supports `data777 serve`, `data777 index`, and root flags)."""

from __future__ import annotations

import argparse
import sys

import uvicorn

from .catalog.lance_store import LanceCatalog
from .server.app import create_app
from .storage.source import create_source


def _build_storage_options(
    backend: str,
    s3_region: str,
    s3_endpoint: str,
) -> dict[str, str] | None:
    if backend != "s3":
        return None
    opts: dict[str, str] = {"region": s3_region or "us-east-1"}
    if s3_endpoint:
        opts["endpoint"] = s3_endpoint
        if s3_endpoint.startswith("http://"):
            opts["allow_http"] = "true"
    return opts


def _add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--data-dir", default="./devdata", help="Directory for Lance dataset and thumbnail cache")
    p.add_argument("--dataset-uri", default=None, help="Optional explicit Lance URI (e.g. s3://rustfs-bucket/ds.lance)")
    p.add_argument("--host", default="0.0.0.0", help="Host interface to bind")
    p.add_argument("--port", type=int, default=8777, help="HTTP port to listen on")
    p.add_argument("--storage", choices=["local", "s3"], default="local", help="Source media storage backend")
    p.add_argument("--s3-bucket", default="", help="S3/RustFS bucket name")
    p.add_argument("--s3-region", default="us-east-1", help="S3 region")
    p.add_argument("--s3-endpoint", default="", help="Custom S3 endpoint (e.g. http://localhost:9000 for RustFS)")
    p.add_argument("--s3-path-style", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--plugins-config", default="plugins.yaml", help="External plugin registration YAML")


def main(argv: list[str] | None = None) -> None:
    args_list = list(sys.argv[1:] if argv is None else argv)

    if args_list and args_list[0] == "index":
        parser = argparse.ArgumentParser(prog="data777 index", description="Index media directory into Lance catalog")
        parser.add_argument("path", help="Local directory or S3 prefix to index")
        _add_common_args(parser)
        ns = parser.parse_args(args_list[1:])
        source = create_source(
            backend=ns.storage,
            bucket=ns.s3_bucket,
            region=ns.s3_region,
            endpoint=ns.s3_endpoint,
            path_style=ns.s3_path_style,
        )
        cat = LanceCatalog(
            data_dir=ns.data_dir,
            dataset_uri=ns.dataset_uri,
            storage_options=_build_storage_options(ns.storage, ns.s3_region, ns.s3_endpoint),
        )
        res = cat.index_media(ns.path, source)
        print(f"Indexed {res['indexed']} new samples ({res['skipped']} skipped, {res['total_scanned']} scanned).")
        return

    if args_list and args_list[0] == "serve":
        args_list = args_list[1:]

    parser = argparse.ArgumentParser(prog="data777", description="DATA777 Multimodal Curation Server (Lance + DuckDB)")
    _add_common_args(parser)
    ns = parser.parse_args(args_list)

    source = create_source(
        backend=ns.storage,
        bucket=ns.s3_bucket,
        region=ns.s3_region,
        endpoint=ns.s3_endpoint,
        path_style=ns.s3_path_style,
    )
    cat = LanceCatalog(
        data_dir=ns.data_dir,
        dataset_uri=ns.dataset_uri,
        storage_options=_build_storage_options(ns.storage, ns.s3_region, ns.s3_endpoint),
    )
    app = create_app(
        data_dir=ns.data_dir,
        catalog=cat,
        source=source,
        plugins_config=ns.plugins_config,
    )
    print(f"data777 listening on http://{ns.host}:{ns.port} (data_dir={ns.data_dir}, storage={ns.storage})")
    uvicorn.run(app, host=ns.host, port=ns.port, log_level="info")


if __name__ == "__main__":
    main()
