import type {
  Commit,
  EmbeddingPoint,
  FieldDef,
  FieldFacet,
  Filter,
  Job,
  OperatorDef,
  Sample,
  Selection,
  SliceCount,
  TagCount,
} from "../types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: init?.body ? { "Content-Type": "application/json" } : undefined,
    ...init,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.error ?? `${res.status} ${res.statusText}`);
  }
  if (res.status === 204 || res.status === 202) {
    return (await res.json().catch(() => undefined)) as T;
  }
  return res.json() as Promise<T>;
}

export function encodeFilter(filter: Filter): string {
  const json = JSON.stringify(filter);
  const bytes = new TextEncoder().encode(json);
  let binary = "";
  bytes.forEach((b) => (binary += String.fromCharCode(b)));
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function filterParam(filter?: Filter): string {
  if (!filter || !filter.stages || filter.stages.length === 0) return "";
  return `filter=${encodeFilter(filter)}`;
}

export function thumbnailUrl(id: number): string {
  return `/api/thumbnails/${id}`;
}

export function previewUrl(id: number): string {
  return `/api/previews/${id}`;
}

export function rerunSampleUrl(id: number, minConfidence = 0): string {
  const qs = minConfidence > 0 ? `?min_confidence=${minConfidence}` : "";
  return `/api/rerun/sample/${id}.rrd${qs}`;
}

export function getSlices(): Promise<{ items: SliceCount[] }> {
  return request("/api/slices");
}

export function getSchema(): Promise<{ fields: FieldDef[] }> {
  return request("/api/schema");
}

export interface ListSamplesResult {
  items: Sample[];
  next_cursor?: string;
  seed?: number;
}

export function listSamples(filter: Filter | undefined, offset: number, limit: number): Promise<ListSamplesResult> {
  const params = [filterParam(filter), `offset=${offset}`, `limit=${limit}`].filter(Boolean).join("&");
  return request(`/api/samples?${params}`);
}

export function countSamples(filter?: Filter): Promise<{ count: number }> {
  const params = filterParam(filter);
  return request(`/api/samples/count${params ? `?${params}` : ""}`);
}

export function getTagCounts(filter?: Filter): Promise<{ items: TagCount[] }> {
  const params = filterParam(filter);
  return request(`/api/tags${params ? `?${params}` : ""}`);
}

export function getFacets(filter?: Filter): Promise<{ items: FieldFacet[] }> {
  const params = filterParam(filter);
  return request(`/api/facets${params ? `?${params}` : ""}`);
}

export function listOperators(): Promise<{ items: OperatorDef[] }> {
  return request("/api/operators");
}

export function runOperator(operatorId: string, params: Record<string, unknown>): Promise<{ job_id: string }> {
  return request(`/api/operators/${operatorId}`, {
    method: "POST",
    body: JSON.stringify(params),
  });
}

export function getEmbeddingMap(field: string, filter?: Filter): Promise<{ items: EmbeddingPoint[] }> {
  const params = filterParam(filter);
  return request(`/api/embeddings/${encodeURIComponent(field)}/map${params ? `?${params}` : ""}`);
}

export function startIndex(path: string): Promise<{ job_id: string }> {
  return request("/api/index", { method: "POST", body: JSON.stringify({ path }) });
}

export interface CreateSetCommitRequest {
  message: string;
  kind: "set";
  field: "tags";
  selection: Selection;
  op: "add" | "remove";
  value: string;
}

export function createSetCommit(req: CreateSetCommitRequest): Promise<{ job_id: string }> {
  return request("/api/commits", { method: "POST", body: JSON.stringify(req) });
}

export function listCommits(offset = 0, limit = 50): Promise<{ items: Commit[] }> {
  return request(`/api/commits?offset=${offset}&limit=${limit}`);
}

export function undo(expectedHead: number | null): Promise<{ job_id: string }> {
  return request("/api/undo", {
    method: "POST",
    body: JSON.stringify(expectedHead == null ? {} : { expected_head: expectedHead }),
  });
}

export function getJob<T = unknown>(id: string, waitSeconds = 0): Promise<Job<T>> {
  return request(`/api/jobs/${id}${waitSeconds > 0 ? `?wait=${waitSeconds}` : ""}`);
}

export async function pollJob<T = unknown>(id: string, onProgress?: (job: Job<T>) => void): Promise<Job<T>> {
  for (;;) {
    const job = await getJob<T>(id, 3);
    onProgress?.(job);
    if (job.status === "succeeded" || job.status === "failed" || job.status === "canceled") {
      return job;
    }
  }
}
