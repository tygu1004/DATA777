"""FastAPI HTTP server implementing the DATA777 API over Lance + DuckDB."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from ..auth import TokenStore
from ..catalog.lance_store import (
    FieldConflictError,
    HeadMovedError,
    LanceCatalog,
    NoParentCommitError,
)
from ..filters import Selection, decode_filter
from ..jobs import CancelToken, JobManager, ProgressCallback
from ..models import FieldDef, PatchItem
from ..plugins import PluginRegistry
from ..storage.source import StorageSource, ThumbnailGenerator, create_source


class StartIndexRequest(BaseModel):
    path: str


class CreateCommitRequest(BaseModel):
    message: str = ""
    kind: str
    field: str
    selection: Selection | None = None
    op: str | None = None
    value: str | None = None
    patches: list[PatchItem] | None = None


class UndoRequest(BaseModel):
    expected_head: int | None = None


class CreateTokenRequest(BaseModel):
    name: str
    expires_at: datetime | None = None


class EmbeddingItem(BaseModel):
    sample_id: int
    vector: list[float]


class UpsertEmbeddingsRequest(BaseModel):
    items: list[EmbeddingItem]


def _err(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def create_app(
    data_dir: str | Path = "./devdata",
    *,
    catalog: LanceCatalog | None = None,
    source: StorageSource | None = None,
    plugins_config: str | Path = "plugins.yaml",
    webdist_dir: str | Path | None = None,
) -> FastAPI:
    data_path = Path(data_dir)
    data_path.mkdir(parents=True, exist_ok=True)

    cat = catalog or LanceCatalog(data_dir=data_path)
    src = source or create_source("local")
    thumbs = ThumbnailGenerator(data_path / "thumbs", src, max_dim=192, quality=82)
    previews = ThumbnailGenerator(data_path / "previews", src, max_dim=1600, quality=88)

    jobs_mgr = JobManager(data_path)
    jobs_mgr.mark_interrupted_on_startup()
    tokens = TokenStore(data_path)
    plugins_reg = PluginRegistry(plugins_config)

    resolved_webdist = (
        Path(webdist_dir)
        if webdist_dir is not None
        else Path(__file__).resolve().parent.parent / "webdist"
    )

    app = FastAPI(title="DATA777", version="0.2.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.catalog = cat
    app.state.jobs = jobs_mgr
    app.state.tokens = tokens

    @app.middleware("http")
    async def bearer_auth_middleware(request: Request, call_next: Any) -> Response:
        header = request.headers.get("Authorization")
        if header:
            if not header.startswith("Bearer "):
                return _err(401, "malformed Authorization header")
            secret = header[len("Bearer ") :]
            if tokens.validate(secret) is None:
                return _err(401, "invalid or expired token")
        return await call_next(request)

    # --- Schema ---

    @app.get("/api/schema")
    async def get_schema() -> dict[str, Any]:
        fields = [f.model_dump(exclude_none=True, exclude={"builtin"}) for f in cat.schema()]
        return {"fields": fields}

    @app.post("/api/schema/fields", status_code=201)
    async def define_field(body: dict[str, Any]) -> Response:
        try:
            fdef = FieldDef.model_validate(body)
            if not fdef.name:
                return _err(400, "invalid field definition")
            created = cat.define_field(fdef)
            return JSONResponse(
                status_code=201,
                content=created.model_dump(exclude_none=True, exclude={"builtin"}),
            )
        except FieldConflictError as exc:
            return _err(409, str(exc))
        except Exception as exc:
            return _err(400, str(exc))

    # --- Indexing ---

    @app.post("/api/index", status_code=202)
    async def start_index(req: StartIndexRequest) -> Response:
        if not req.path:
            return _err(400, "path is required")

        def run_index(token: CancelToken, report: ProgressCallback) -> dict[str, int]:
            return cat.index_media(req.path, src, cancel_token=token, progress_cb=report)

        job = jobs_mgr.enqueue("index", run_index)
        return JSONResponse(status_code=202, content={"job_id": job.id})

    # --- Samples, Counts, Tags, Facets ---

    @app.get("/api/samples")
    async def list_samples(
        filter: str | None = Query(default=None),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=1000),
        cursor: str | None = Query(default=None),
        at_commit: int | None = Query(default=None),
    ) -> Response:
        try:
            flt = decode_filter(filter)
            res = await asyncio.to_thread(
                cat.list_samples, flt, offset=offset, limit=limit, cursor=cursor, at_commit=at_commit
            )
        except KeyError as exc:
            return _err(404, str(exc))
        except ValueError as exc:
            return _err(400, str(exc))
        except Exception as exc:
            return _err(500, str(exc))

        payload: dict[str, Any] = {
            "items": [s.model_dump(exclude={"scalars"} if not s.scalars else set()) for s in res.items]
        }
        if res.next_cursor:
            payload["next_cursor"] = res.next_cursor
        if res.seed is not None:
            payload["seed"] = res.seed
        return JSONResponse(content=payload)

    @app.get("/api/samples/count")
    async def count_samples(
        filter: str | None = Query(default=None),
        at_commit: int | None = Query(default=None),
    ) -> Response:
        try:
            flt = decode_filter(filter)
            cnt = await asyncio.to_thread(cat.count_samples, flt, at_commit=at_commit)
            return JSONResponse(content={"count": cnt})
        except ValueError as exc:
            return _err(400, str(exc))
        except Exception as exc:
            return _err(500, str(exc))

    @app.get("/api/tags")
    async def get_tag_counts(
        filter: str | None = Query(default=None),
        at_commit: int | None = Query(default=None),
    ) -> Response:
        try:
            flt = decode_filter(filter)
            items = await asyncio.to_thread(cat.tag_counts, flt, at_commit=at_commit)
            return JSONResponse(content={"items": [t.model_dump() for t in items]})
        except ValueError as exc:
            return _err(400, str(exc))
        except Exception as exc:
            return _err(500, str(exc))

    @app.get("/api/facets")
    async def get_facets(
        filter: str | None = Query(default=None),
        at_commit: int | None = Query(default=None),
    ) -> Response:
        try:
            flt = decode_filter(filter)
            items = await asyncio.to_thread(cat.facets, flt, at_commit=at_commit)
            return JSONResponse(content={"items": [f.model_dump(exclude_none=True) for f in items]})
        except ValueError as exc:
            return _err(400, str(exc))
        except Exception as exc:
            return _err(500, str(exc))

    @app.get("/api/slices")
    async def get_slices(at_commit: int | None = Query(default=None)) -> Response:
        try:
            items = await asyncio.to_thread(cat.list_slices, at_commit=at_commit)
            return JSONResponse(content={"items": items})
        except Exception as exc:
            return _err(500, str(exc))

    @app.get("/api/groups/{group_id}")
    async def get_group_samples(group_id: int, at_commit: int | None = Query(default=None)) -> Response:
        try:
            items = await asyncio.to_thread(cat.get_group_samples, group_id, at_commit=at_commit)
            return JSONResponse(
                content={"items": [s.model_dump(exclude={"scalars"} if not s.scalars else set()) for s in items]}
            )
        except Exception as exc:
            return _err(500, str(exc))

    @app.get("/api/rerun/sample/{sample_id}.rrd")
    async def get_sample_rerun_rrd(
        sample_id: int,
        at_commit: int | None = Query(default=None),
        min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
    ) -> Response:
        from ..rerun_bridge import build_rerun_rrd_for_sample

        try:
            rrd_bytes = await asyncio.to_thread(
                build_rerun_rrd_for_sample,
                cat,
                src,
                sample_id,
                at_commit=at_commit,
                min_confidence=min_confidence,
            )
            return Response(
                content=rrd_bytes,
                media_type="application/octet-stream",
                headers={"Cache-Control": "no-store"},
            )
        except KeyError:
            return _err(404, f"sample {sample_id} not found")
        except Exception as exc:
            return _err(500, str(exc))

    # --- Thumbnails & Previews ---

    @app.get("/api/thumbnails/{sample_id}")
    async def get_thumbnail(sample_id: int) -> Response:
        try:
            src_path = await asyncio.to_thread(cat.get_sample_path, sample_id)
        except KeyError:
            return _err(404, "sample not found")
        try:
            cached = await asyncio.to_thread(thumbs.get_or_generate, sample_id, src_path)
            return FileResponse(
                cached,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=31536000, immutable"},
            )
        except Exception as exc:
            return _err(500, str(exc))

    @app.get("/api/previews/{sample_id}")
    async def get_preview(sample_id: int) -> Response:
        try:
            src_path = await asyncio.to_thread(cat.get_sample_path, sample_id)
        except KeyError:
            return _err(404, "sample not found")
        try:
            cached = await asyncio.to_thread(previews.get_or_generate, sample_id, src_path)
            return FileResponse(
                cached,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=31536000, immutable"},
            )
        except Exception as exc:
            return _err(500, str(exc))

    # --- Commits & Undo ---

    @app.post("/api/commits", status_code=202)
    async def create_commit(req: CreateCommitRequest) -> Response:
        if req.kind == "set":
            if req.selection is None or not req.op or req.value is None:
                return _err(400, "selection, op, and value are required for a set commit")
            sel = req.selection
            op = req.op
            val = req.value
            msg = req.message or f'{op} "{val}"'

            def run_set(_tok: CancelToken, report: ProgressCallback) -> dict[str, Any]:
                c = cat.apply_set(sel, req.field, op, val, msg, progress_cb=report)
                return {
                    "commit_id": c.id,
                    "parent_id": c.parent_id,
                    "affected_count": c.affected_count,
                }

            job = jobs_mgr.enqueue("commit", run_set)
            return JSONResponse(status_code=202, content={"job_id": job.id})

        if req.kind == "patch":
            if not req.patches:
                return _err(400, "patches must be a non-empty array")
            patches = req.patches
            msg = req.message or f"patch {req.field}"

            def run_patch(_tok: CancelToken, _report: ProgressCallback) -> dict[str, Any]:
                c = cat.apply_patch(req.field, patches, msg)
                return {
                    "commit_id": c.id,
                    "parent_id": c.parent_id,
                    "affected_count": c.affected_count,
                }

            job = jobs_mgr.enqueue("commit", run_patch)
            return JSONResponse(status_code=202, content={"job_id": job.id})

        return _err(400, 'kind must be "set" or "patch"')

    @app.get("/api/commits")
    async def list_commits(
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        commits = cat.list_commits(offset=offset, limit=limit)
        return {"items": [c.model_dump(mode="json") for c in commits]}

    @app.post("/api/undo", status_code=202)
    async def undo_commit(request: Request) -> Response:
        expected_head: int | None = None
        try:
            body_bytes = await request.body()
            if body_bytes:
                parsed = UndoRequest.model_validate_json(body_bytes)
                expected_head = parsed.expected_head
        except Exception:
            pass

        head = cat.head()
        if head is None:
            return _err(409, "no parent commit to undo to")
        if expected_head is not None and expected_head != head:
            return _err(409, f"HEAD moved: expected {expected_head}, current is {head}")

        def run_undo(_tok: CancelToken, _report: ProgressCallback) -> dict[str, Any]:
            new_head = cat.undo(expected_head=expected_head)
            return {"head_commit_id": new_head}

        job = jobs_mgr.enqueue("undo", run_undo)
        return JSONResponse(status_code=202, content={"job_id": job.id})

    # --- Jobs ---

    @app.get("/api/jobs")
    async def list_jobs(status: str | None = Query(default=None)) -> dict[str, Any]:
        items = jobs_mgr.list_jobs(status=status)
        return {"items": [j.model_dump(mode="json", exclude_none=True) for j in items]}

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str, wait: float = Query(default=0.0, ge=0.0, le=30.0)) -> Response:
        job = await asyncio.to_thread(jobs_mgr.get, job_id, wait)
        if job is None:
            return _err(404, f"job {job_id} not found")
        return JSONResponse(content=job.model_dump(mode="json", exclude_none=True))

    @app.post("/api/jobs/{job_id}/cancel", status_code=204)
    async def cancel_job(job_id: str) -> Response:
        try:
            jobs_mgr.cancel(job_id)
            return Response(status_code=204)
        except KeyError as exc:
            return _err(404, str(exc))
        except ValueError as exc:
            return _err(409, str(exc))

    # --- Tokens ---

    @app.post("/api/tokens", status_code=201)
    async def create_token(req: CreateTokenRequest) -> Response:
        if not req.name:
            return _err(400, "name is required")
        secret = tokens.create(req.name, req.expires_at)
        return JSONResponse(status_code=201, content=secret.model_dump(mode="json"))

    @app.get("/api/tokens")
    async def list_tokens() -> dict[str, Any]:
        return {"items": [t.model_dump(mode="json") for t in tokens.list_tokens()]}

    @app.delete("/api/tokens/{token_id}", status_code=204)
    async def revoke_token(token_id: str) -> Response:
        try:
            tokens.revoke(token_id)
            return Response(status_code=204)
        except KeyError as exc:
            return _err(404, str(exc))

    # --- Embeddings ---

    @app.post("/api/embeddings/{field}", status_code=204)
    async def upsert_embeddings(field: str, req: UpsertEmbeddingsRequest) -> Response:
        try:
            await asyncio.to_thread(
                cat.upsert_embeddings,
                field,
                [it.model_dump() for it in req.items],
            )
            return Response(status_code=204)
        except FieldConflictError as exc:
            return _err(409, str(exc))
        except Exception as exc:
            return _err(400, str(exc))

    @app.get("/api/embeddings/{field}/map")
    async def get_embedding_map(
        field: str,
        filter: str | None = Query(default=None),
        at_commit: int | None = Query(default=None),
    ) -> Response:
        from .. import brain

        try:
            flt = decode_filter(filter)
            pts = await asyncio.to_thread(
                brain.project_embeddings_2d, cat, field, flt=flt, at_commit=at_commit
            )
            return JSONResponse(content={"items": pts})
        except ValueError as exc:
            return _err(404, str(exc))
        except Exception as exc:
            return _err(500, str(exc))

    @app.get("/api/embeddings/{field}/{sample_id}")
    async def get_embedding(field: str, sample_id: int) -> Response:
        try:
            vec = await asyncio.to_thread(cat.get_embedding, field, sample_id)
            return JSONResponse(content={"sample_id": sample_id, "vector": vec})
        except KeyError as exc:
            return _err(404, str(exc))

    # --- Built-in Operators (Cmd+K Palette) ---

    @app.get("/api/operators")
    async def list_builtin_operators() -> dict[str, Any]:
        from .. import brain

        return {"items": brain.BUILTIN_OPERATORS}

    @app.post("/api/operators/{operator_id}", status_code=202)
    async def run_builtin_operator(operator_id: str, payload: dict[str, Any] | None = None) -> Response:
        from .. import brain

        known = {op["id"] for op in brain.BUILTIN_OPERATORS}
        if operator_id not in known:
            return _err(404, f"operator {operator_id!r} not found")
        params = payload or {}

        def _exec(tok: CancelToken, report: ProgressCallback) -> Any:
            return brain.run_builtin_operator(
                operator_id, params, cat, src, cancel_token=tok, progress_cb=report
            )

        job = jobs_mgr.enqueue(f"operator:{operator_id}", _exec)
        return JSONResponse(status_code=202, content={"job_id": job.id})

    # --- Plugins ---

    @app.get("/api/plugins")
    async def list_plugins() -> dict[str, Any]:
        return {"items": plugins_reg.list_plugins()}

    @app.post("/api/plugins/reload")
    async def reload_plugins() -> dict[str, Any]:
        items = await asyncio.to_thread(plugins_reg.reload)
        return {"items": items}

    @app.post("/api/plugins/{plugin}/operators/{operator}", status_code=202)
    async def run_operator(plugin: str, operator: str, payload: dict[str, Any]) -> Response:
        if plugins_reg.get(plugin) is None:
            return _err(404, f"plugin {plugin!r} not found")

        def run_op(_tok: CancelToken, _report: ProgressCallback) -> Any:
            return plugins_reg.invoke_operator(plugin, operator, payload)

        job = jobs_mgr.enqueue(f"operator:{plugin}/{operator}", run_op)
        return JSONResponse(status_code=202, content={"job_id": job.id})

    @app.get("/api/plugins/{plugin}/panels/{panel}/{rest:path}")
    async def proxy_panel(plugin: str, panel: str, rest: str) -> Response:
        p = plugins_reg.get(plugin)
        if p is None:
            return _err(404, f"plugin {plugin!r} not found")
        target = f"{p['url']}/panels/{panel}/{rest}".rstrip("/")
        resp = await asyncio.to_thread(requests.get, target, timeout=15.0)
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "text/html"),
        )

    # --- Bundled WebGPU Frontend Static Handler ---

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> Response:
        if full_path.startswith("api/"):
            return _err(404, "not found")
        if resolved_webdist.exists():
            candidate = (resolved_webdist / full_path).resolve()
            if full_path and candidate.is_file() and str(candidate).startswith(str(resolved_webdist.resolve())):
                media_type = "application/wasm" if candidate.suffix == ".wasm" else None
                return FileResponse(candidate, media_type=media_type)
            index_html = resolved_webdist / "index.html"
            if index_html.is_file():
                return FileResponse(index_html)
        return JSONResponse(content={"name": "data777", "status": "ok", "ui": "not built yet"})

    return app
