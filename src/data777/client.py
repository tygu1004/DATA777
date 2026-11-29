"""HTTP Client for remote DATA777 server collaboration."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Iterator

import requests
from pydantic import BaseModel

from .filters import Selection, dump_model, encode_filter
from .models import (
    LABEL_TYPES,
    Commit,
    FieldDef,
    FieldFacet,
    Job,
    Sample,
    TagCount,
    TokenMeta,
    TokenSecret,
)
from .view import View


class APIError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


class JobFailed(Exception):
    def __init__(self, job: Job):
        super().__init__(job.error or f"job {job.id} failed")
        self.job = job


class JobHandle:
    def __init__(self, client: "Client", job_id: str):
        self._client = client
        self.id = job_id
        self._last: Job | None = None

    def wait(self, poll_seconds: float = 3.0, timeout: float | None = None) -> Job:
        start = time.monotonic()
        while True:
            job = self._client.job(self.id, wait=poll_seconds)
            self._last = job
            if job.status in ("succeeded", "failed", "canceled"):
                if job.status == "failed":
                    raise JobFailed(job)
                return job
            if timeout is not None and time.monotonic() - start > timeout:
                raise TimeoutError(f"job {self.id} did not reach a terminal state within {timeout}s")

    @property
    def result(self) -> Any:
        if self._last is None or self._last.status not in ("succeeded", "failed", "canceled"):
            self.wait()
        return self._last.result  # type: ignore[union-attr]

    def cancel(self) -> None:
        self._client.cancel_job(self.id)


class Client:
    def __init__(self, base_url: str, token: str | None = None, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.session = requests.Session()
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self._schema_cache: dict[str, FieldDef] | None = None

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = self.session.request(method, f"{self.base_url}{path}", timeout=self.timeout, **kwargs)
        if not resp.ok:
            try:
                message = resp.json().get("error", resp.text)
            except ValueError:
                message = resp.text
            raise APIError(resp.status_code, message)
        if not resp.content:
            return None
        return resp.json()

    # --- Schema ---

    def schema(self) -> list[FieldDef]:
        return [FieldDef(**f) for f in self._request("GET", "/api/schema")["fields"]]

    def define_field(self, field: FieldDef | dict[str, Any]) -> FieldDef:
        result = self._request("POST", "/api/schema/fields", json=dump_model(field))
        self._schema_cache = None
        return FieldDef(**result)

    def _schema_map(self) -> dict[str, FieldDef]:
        if self._schema_cache is None:
            self._schema_cache = {f.name: f for f in self.schema()}
        return self._schema_cache

    def _parse_sample(self, raw: dict[str, Any]) -> Sample:
        schema = self._schema_map()
        labels: dict[str, list[Any]] = {}
        for field, items in (raw.get("labels") or {}).items():
            field_def = schema.get(field)
            model = LABEL_TYPES.get(field_def.type) if field_def and field_def.type else None
            labels[field] = [model(**item) if isinstance(item, dict) else item for item in items] if model else items
        return Sample(**{**raw, "labels": labels})

    # --- Reads ---

    def sample_page(
        self,
        filter: BaseModel | dict[str, Any] | None = None,
        offset: int = 0,
        limit: int = 200,
        at_commit: int | None = None,
    ) -> tuple[list[Sample], str | None]:
        params: dict[str, Any] = {"offset": offset, "limit": limit}
        encoded = encode_filter(filter)
        if encoded:
            params["filter"] = encoded
        if at_commit is not None:
            params["at_commit"] = at_commit
        data = self._request("GET", "/api/samples", params=params)
        return [self._parse_sample(s) for s in data["items"]], data.get("next_cursor")

    def samples(
        self, filter: BaseModel | dict[str, Any] | None = None, at_commit: int | None = None
    ) -> Iterator[Sample]:
        cursor: str | None = None
        encoded = encode_filter(filter)
        while True:
            params: dict[str, Any] = {"limit": 200}
            if encoded:
                params["filter"] = encoded
            if at_commit is not None:
                params["at_commit"] = at_commit
            if cursor:
                params["cursor"] = cursor
            data = self._request("GET", "/api/samples", params=params)
            for raw in data["items"]:
                yield self._parse_sample(raw)
            cursor = data.get("next_cursor")
            if not cursor:
                return

    def count(self, filter: BaseModel | dict[str, Any] | None = None, at_commit: int | None = None) -> int:
        params: dict[str, Any] = {}
        encoded = encode_filter(filter)
        if encoded:
            params["filter"] = encoded
        if at_commit is not None:
            params["at_commit"] = at_commit
        return int(self._request("GET", "/api/samples/count", params=params)["count"])

    def tag_counts(
        self, filter: BaseModel | dict[str, Any] | None = None, at_commit: int | None = None
    ) -> list[TagCount]:
        params: dict[str, Any] = {}
        encoded = encode_filter(filter)
        if encoded:
            params["filter"] = encoded
        if at_commit is not None:
            params["at_commit"] = at_commit
        return [TagCount(**t) for t in self._request("GET", "/api/tags", params=params)["items"]]

    def facets(
        self, filter: BaseModel | dict[str, Any] | None = None, at_commit: int | None = None
    ) -> list[FieldFacet]:
        params: dict[str, Any] = {}
        encoded = encode_filter(filter)
        if encoded:
            params["filter"] = encoded
        if at_commit is not None:
            params["at_commit"] = at_commit
        return [FieldFacet(**f) for f in self._request("GET", "/api/facets", params=params)["items"]]

    # --- Mutations ---

    def tag(
        self,
        selection: Selection | dict[str, Any],
        tag: str,
        op: str = "add",
        message: str | None = None,
    ) -> JobHandle:
        body = {
            "message": message or f'{op} "{tag}"',
            "kind": "set",
            "field": "tags",
            "selection": dump_model(selection),
            "op": op,
            "value": tag,
        }
        data = self._request("POST", "/api/commits", json=body)
        return JobHandle(self, data["job_id"])

    def patch(self, field: str, patches: list[dict[str, Any]], message: str | None = None) -> JobHandle:
        body = {
            "message": message or f"patch {field}",
            "kind": "patch",
            "field": field,
            "patches": patches,
        }
        data = self._request("POST", "/api/commits", json=body)
        return JobHandle(self, data["job_id"])

    def commits(self, offset: int = 0, limit: int = 50) -> list[Commit]:
        items = self._request("GET", "/api/commits", params={"offset": offset, "limit": limit})["items"]
        return [Commit(**c) for c in items]

    def head(self) -> int | None:
        for c in self.commits(0, 1):
            if c.is_head:
                return c.id
        return None

    def undo(self, expected_head: int | None = None) -> JobHandle:
        body = {"expected_head": expected_head} if expected_head is not None else {}
        data = self._request("POST", "/api/undo", json=body)
        return JobHandle(self, data["job_id"])

    def index(self, path: str) -> JobHandle:
        data = self._request("POST", "/api/index", json={"path": path})
        return JobHandle(self, data["job_id"])

    # --- Embeddings ---

    def upsert_embeddings(self, field: str, items: list[dict[str, Any]]) -> None:
        self._request("POST", f"/api/embeddings/{field}", json={"items": items})

    def get_embedding(self, field: str, sample_id: int) -> list[float]:
        return list(self._request("GET", f"/api/embeddings/{field}/{sample_id}")["vector"])

    # --- Jobs ---

    def job(self, job_id: str, wait: float = 0.0) -> Job:
        params = {"wait": int(wait)} if wait > 0 else {}
        return Job(**self._request("GET", f"/api/jobs/{job_id}", params=params))

    def jobs(self, status: str | None = None) -> list[Job]:
        params = {"status": status} if status else {}
        return [Job(**j) for j in self._request("GET", "/api/jobs", params=params)["items"]]

    def cancel_job(self, job_id: str) -> None:
        self._request("POST", f"/api/jobs/{job_id}/cancel")

    # --- Tokens ---

    def create_token(self, name: str, expires_at: datetime | None = None) -> TokenSecret:
        body: dict[str, Any] = {"name": name}
        if expires_at is not None:
            body["expires_at"] = expires_at.isoformat()
        return TokenSecret(**self._request("POST", "/api/tokens", json=body))

    def list_tokens(self) -> list[TokenMeta]:
        return [TokenMeta(**t) for t in self._request("GET", "/api/tokens")["items"]]

    def revoke_token(self, token_id: str) -> None:
        self._request("DELETE", f"/api/tokens/{token_id}")

    # --- View ---

    def view(
        self,
        filter: BaseModel | dict[str, Any] | None = None,
        at_commit: int | None = None,
    ) -> View:
        return View(self, filter=filter, at_commit=at_commit)


def connect(base_url: str = "http://localhost:8777", token: str | None = None, timeout: float = 30.0) -> Client:
    return Client(base_url=base_url, token=token, timeout=timeout)
