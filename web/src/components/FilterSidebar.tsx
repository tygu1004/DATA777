import {
  BarChart3,
  Check,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  Filter as FilterIcon,
  Layers,
  Plus,
  Search,
  SlidersHorizontal,
  Sparkles,
  Tag as TagIcon,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useFacets, useSchema, useTagCounts } from "../hooks/useSamples";
import type { FieldFacet, Filter, Predicate } from "../types";

interface Props {
  filter?: Filter;
  activeTags: string[];
  onToggleTag: (tag: string) => void;
  onClear: () => void;
  predicates: Predicate[];
  onAddPredicate: (p: Predicate) => void;
  onRemovePredicate: (index: number) => void;
  onClearPredicates: () => void;
  nearSample: number | null;
  onClearNear: () => void;
  minConfidence: number;
  onMinConfidenceChange: (v: number) => void;
  hiddenLabelFields: Set<string>;
  onToggleLabelFieldVisibility: (field: string) => void;
}

const STRING_OPS = [
  { label: "equals (=)", value: "eq" },
  { label: "not equals (≠)", value: "neq" },
  { label: "contains", value: "contains" },
  { label: "in list", value: "in" },
  { label: "not in list", value: "not_in" },
] as const;

const NUMERIC_OPS = [
  { label: "equals (=)", value: "eq" },
  { label: "not equals (≠)", value: "neq" },
  { label: "less than (<)", value: "lt" },
  { label: "less or equal (≤)", value: "lte" },
  { label: "greater than (>)", value: "gt" },
  { label: "greater or equal (≥)", value: "gte" },
  { label: "in list", value: "in" },
  { label: "not in list", value: "not_in" },
] as const;

function opsFor(type?: string) {
  return type === "string" ? STRING_OPS : NUMERIC_OPS;
}

function parseValue(raw: string, type: string | undefined, op: string): unknown {
  const toTyped = (s: string) => (type === "string" ? s : Number(s));
  if (op === "in" || op === "not_in") {
    return raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .map(toTyped);
  }
  return toTyped(raw.trim());
}

function formatNum(n: number, fieldName: string): string {
  if (fieldName === "filesize") {
    if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)}MB`;
    if (n >= 1024) return `${(n / 1024).toFixed(0)}KB`;
    return `${Math.round(n)}B`;
  }
  if (Number.isInteger(n)) return n.toLocaleString();
  return n.toFixed(2);
}

function formatPredicate(p: Predicate): string {
  if (p.op === "elem_match" && Array.isArray(p.value)) {
    const inner = (p.value as Predicate[]).map((sp) => `${sp.field}=${String(sp.value)}`).join(" & ");
    return `${p.field}[${inner}]`;
  }
  const value = Array.isArray(p.value) ? p.value.join(", ") : String(p.value);
  const opMap: Record<string, string> = {
    eq: "=",
    neq: "≠",
    lt: "<",
    lte: "≤",
    gt: ">",
    gte: "≥",
    contains: "~",
    in: "in",
    not_in: "not in",
  };
  return `${p.field} ${opMap[p.op] ?? p.op} ${value}`;
}

function colorForLabel(name: string): string {
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) | 0;
  return `hsl(${Math.abs(hash) % 360}, 82%, 62%)`;
}

export default function FilterSidebar({
  filter,
  activeTags,
  onToggleTag,
  onClear,
  predicates,
  onAddPredicate,
  onRemovePredicate,
  onClearPredicates,
  nearSample,
  onClearNear,
  minConfidence,
  onMinConfidenceChange,
  hiddenLabelFields,
  onToggleLabelFieldVisibility,
}: Props) {
  const { data: tags, isLoading: tagsLoading } = useTagCounts(filter);
  const { data: facets } = useFacets(filter);
  const { data: fields } = useSchema();
  const scalarFields = useMemo(() => fields?.filter((f) => f.kind === "scalar") ?? [], [fields]);

  const [openSections, setOpenSections] = useState<Record<string, boolean>>({
    tags: true,
    labels: true,
    scalars: true,
    custom: false,
  });
  const toggleSection = (key: string) =>
    setOpenSections((prev) => ({ ...prev, [key]: !prev[key] }));

  const [field, setField] = useState("");
  const [op, setOp] = useState<string>("gte");
  const [value, setValue] = useState("");
  const [tagQuery, setTagQuery] = useState("");

  const activeField = scalarFields.find((f) => f.name === field) ?? scalarFields[0];
  const ops = opsFor(activeField?.type);

  const addPredicate = () => {
    if (!activeField || !value.trim()) return;
    onAddPredicate({ field: activeField.name, op, value: parseValue(value, activeField.type, op) });
    setValue("");
  };

  const labelFacets = useMemo(
    () => (facets ?? []).filter((f) => f.kind.startsWith("labels:")),
    [facets],
  );
  const numericFacets = useMemo(
    () => (facets ?? []).filter((f) => f.kind === "numeric"),
    [facets],
  );
  const categoricalFacets = useMemo(
    () => (facets ?? []).filter((f) => f.kind === "categorical"),
    [facets],
  );

  const hasAnyFilter =
    activeTags.length > 0 || predicates.length > 0 || nearSample != null || minConfidence > 0;

  const filteredTags = useMemo(() => {
    if (!tags) return [];
    if (!tagQuery.trim()) return tags;
    const q = tagQuery.toLowerCase();
    return tags.filter((t) => t.tag.toLowerCase().includes(q));
  }, [tags, tagQuery]);

  const maxTagCount = useMemo(() => {
    if (!tags || tags.length === 0) return 1;
    return Math.max(...tags.map((t) => t.count), 1);
  }, [tags]);

  const toggleClassFilter = (labelField: string, className: string) => {
    const existingIdx = predicates.findIndex(
      (p) =>
        p.field === labelField &&
        p.op === "elem_match" &&
        Array.isArray(p.value) &&
        (p.value as Predicate[]).some((sp) => sp.field === "label" && sp.value === className),
    );
    if (existingIdx >= 0) {
      onRemovePredicate(existingIdx);
    } else {
      const sub: Predicate[] = [{ field: "label", op: "eq", value: className }];
      if (minConfidence > 0) {
        sub.push({ field: "confidence", op: "gte", value: minConfidence });
      }
      onAddPredicate({ field: labelField, op: "elem_match", value: sub });
    }
  };

  const applyBinRange = (f: FieldFacet, low: number, high: number) => {
    onAddPredicate({ field: f.field, op: "gte", value: low });
    onAddPredicate({ field: f.field, op: "lte", value: high });
  };

  return (
    <aside className="flex w-76 shrink-0 flex-col border-r border-slate-800/80 bg-[#0b0d15] text-slate-200 select-none z-10">
      {/* Sidebar Header */}
      <div className="flex h-11 items-center justify-between border-b border-slate-800/60 px-4">
        <div className="flex items-center gap-2">
          <FilterIcon className="h-3.5 w-3.5 text-indigo-400" />
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Facets & Filters
          </span>
          {hasAnyFilter && (
            <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-indigo-500/20 px-1 text-[10px] font-mono text-indigo-300">
              {activeTags.length + predicates.length + (nearSample != null ? 1 : 0) + (minConfidence > 0 ? 1 : 0)}
            </span>
          )}
        </div>

        {hasAnyFilter && (
          <button
            onClick={() => {
              onClear();
              onClearPredicates();
              onClearNear();
              onMinConfidenceChange(0);
            }}
            className="flex items-center gap-1 text-[11px] font-medium text-slate-400 hover:text-indigo-300 transition-colors"
          >
            <X className="h-3 w-3" />
            <span>Reset</span>
          </button>
        )}
      </div>

      <div className="flex-1 overflow-y-auto p-3 space-y-3">
        {/* Similarity Search Active Banner */}
        {nearSample != null && (
          <div className="rounded-lg border border-purple-500/30 bg-purple-950/20 p-2.5 shadow-sm">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-xs font-medium text-purple-300">
                <Sparkles className="h-3.5 w-3.5 text-purple-400" />
                <span>Similarity Sort</span>
              </div>
              <button
                onClick={onClearNear}
                className="rounded p-0.5 text-purple-400 hover:bg-purple-900/40 hover:text-purple-200 transition-colors"
                title="Clear similarity search"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div className="mt-1 text-[11px] text-purple-300/80 font-mono">
              Near sample <span className="font-semibold text-purple-200">#{nearSample}</span>
            </div>
          </div>
        )}

        {/* Active Filter Chips */}
        {predicates.length > 0 && (
          <div className="space-y-1.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Active Predicates
            </div>
            <div className="flex flex-wrap gap-1">
              {predicates.map((p, i) => (
                <div
                  key={i}
                  className="group flex items-center gap-1 rounded-md border border-indigo-500/30 bg-indigo-950/30 px-2 py-1 text-[11px] font-mono text-indigo-200"
                >
                  <span className="truncate max-w-[190px]">{formatPredicate(p)}</span>
                  <button
                    onClick={() => onRemovePredicate(i)}
                    className="rounded p-0.5 text-indigo-400 hover:text-red-300 transition-colors"
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* 1. TAGS SECTION */}
        <div className="rounded-xl border border-slate-800/80 bg-slate-900/30 overflow-hidden">
          <button
            onClick={() => toggleSection("tags")}
            className="flex w-full items-center justify-between px-3 py-2 text-left hover:bg-slate-800/40 transition-colors"
          >
            <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
              {openSections.tags ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
              <TagIcon className="h-3.5 w-3.5 text-indigo-400" />
              <span>Sample Tags</span>
            </div>
            <span className="text-[10px] text-slate-500 font-mono">{tags?.length ?? 0}</span>
          </button>

          {openSections.tags && (
            <div className="px-3 pb-3 pt-1 space-y-2 border-t border-slate-800/50">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
                <input
                  type="text"
                  value={tagQuery}
                  onChange={(e) => setTagQuery(e.target.value)}
                  placeholder="Filter tags…"
                  className="w-full rounded-lg border border-slate-800 bg-slate-950/70 py-1 pl-7 pr-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
                />
              </div>

              {tagsLoading && <div className="py-2 text-center text-xs text-slate-500">Loading…</div>}
              {!tagsLoading && (tags?.length ?? 0) === 0 && (
                <div className="py-2 text-center text-[11px] text-slate-500">No tags in current view.</div>
              )}

              <div className="space-y-1 max-h-48 overflow-y-auto pr-0.5">
                {filteredTags.map((t) => {
                  const active = activeTags.includes(t.tag);
                  const pct = Math.max(5, Math.round((t.count / maxTagCount) * 100));
                  return (
                    <button
                      key={t.tag}
                      onClick={() => onToggleTag(t.tag)}
                      className={`group relative flex w-full items-center justify-between overflow-hidden rounded-lg border px-2.5 py-1.5 text-xs transition-all ${
                        active
                          ? "border-indigo-500/60 bg-indigo-950/40 text-indigo-200"
                          : "border-slate-800/60 bg-slate-950/40 text-slate-300 hover:border-slate-700"
                      }`}
                    >
                      <div
                        className={`pointer-events-none absolute inset-y-0 left-0 ${
                          active ? "bg-indigo-500/20" : "bg-slate-800/40"
                        }`}
                        style={{ width: `${pct}%` }}
                      />
                      <div className="relative z-10 flex items-center gap-2 min-w-0">
                        <div
                          className={`flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded border ${
                            active ? "border-indigo-400 bg-indigo-600 text-white" : "border-slate-600"
                          }`}
                        >
                          {active && <Check className="h-2.5 w-2.5 stroke-[3]" />}
                        </div>
                        <span className="truncate font-medium">{t.tag}</span>
                      </div>
                      <span className="relative z-10 font-mono text-[10px] text-slate-400">{t.count}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>

        {/* 2. LABELS & CONFIDENCE SECTION (FiftyOne-style) */}
        <div className="rounded-xl border border-slate-800/80 bg-slate-900/30 overflow-hidden">
          <button
            onClick={() => toggleSection("labels")}
            className="flex w-full items-center justify-between px-3 py-2 text-left hover:bg-slate-800/40 transition-colors"
          >
            <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
              {openSections.labels ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
              <Layers className="h-3.5 w-3.5 text-emerald-400" />
              <span>Labels & Detections</span>
            </div>
            <span className="text-[10px] text-slate-500 font-mono">{labelFacets.length}</span>
          </button>

          {openSections.labels && (
            <div className="px-3 pb-3 pt-2 space-y-3 border-t border-slate-800/50">
              {/* Confidence Slider */}
              <div className="space-y-1">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="text-slate-400 font-medium">Overlay Confidence</span>
                  <span className="font-mono text-emerald-400">≥ {minConfidence.toFixed(2)}</span>
                </div>
                <input
                  type="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={minConfidence}
                  onChange={(e) => onMinConfidenceChange(Number(e.target.value))}
                  className="w-full accent-emerald-500 h-1.5 bg-slate-800 rounded-lg cursor-pointer"
                />
              </div>

              {labelFacets.length === 0 ? (
                <div className="py-1 text-center text-[11px] text-slate-500">
                  No label fields defined yet.
                </div>
              ) : (
                labelFacets.map((lf) => {
                  const hidden = hiddenLabelFields.has(lf.field);
                  const buckets = lf.top_values ?? [];
                  const maxCnt = Math.max(...buckets.map((b) => b.count), 1);
                  return (
                    <div key={lf.field} className="space-y-1.5 rounded-lg border border-slate-800/70 bg-slate-950/50 p-2">
                      <div className="flex items-center justify-between">
                        <span className="font-mono text-xs font-semibold text-slate-200">{lf.field}</span>
                        <button
                          onClick={() => onToggleLabelFieldVisibility(lf.field)}
                          title={hidden ? "Show overlay" : "Hide overlay"}
                          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
                        >
                          {hidden ? <EyeOff className="h-3.5 w-3.5 text-slate-500" /> : <Eye className="h-3.5 w-3.5 text-emerald-400" />}
                        </button>
                      </div>

                      {buckets.length === 0 ? (
                        <div className="text-[10px] text-slate-500 italic">No annotations in view</div>
                      ) : (
                        <div className="space-y-1 max-h-40 overflow-y-auto">
                          {buckets.map((b) => {
                            const color = colorForLabel(lf.field + b.value);
                            const isFiltered = predicates.some(
                              (p) =>
                                p.field === lf.field &&
                                p.op === "elem_match" &&
                                Array.isArray(p.value) &&
                                (p.value as Predicate[]).some((sp) => sp.field === "label" && sp.value === b.value),
                            );
                            const pct = Math.max(6, Math.round((b.count / maxCnt) * 100));
                            return (
                              <button
                                key={b.value}
                                onClick={() => toggleClassFilter(lf.field, b.value)}
                                className={`relative flex w-full items-center justify-between overflow-hidden rounded px-2 py-1 text-[11px] transition-all ${
                                  isFiltered
                                    ? "border border-emerald-500/60 bg-emerald-950/30 text-emerald-200"
                                    : "border border-transparent hover:bg-slate-800/60 text-slate-300"
                                }`}
                              >
                                <div
                                  className="pointer-events-none absolute inset-y-0 left-0 opacity-20"
                                  style={{ width: `${pct}%`, backgroundColor: color }}
                                />
                                <div className="relative z-10 flex items-center gap-1.5 truncate">
                                  <span className="h-2 w-2 rounded-full shrink-0" style={{ backgroundColor: color }} />
                                  <span className="truncate">{b.value}</span>
                                </div>
                                <span className="relative z-10 font-mono text-[10px] text-slate-400">{b.count}</span>
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>

        {/* 3. METADATA HISTOGRAMS & SCALARS (Powered by DuckDB /api/facets) */}
        <div className="rounded-xl border border-slate-800/80 bg-slate-900/30 overflow-hidden">
          <button
            onClick={() => toggleSection("scalars")}
            className="flex w-full items-center justify-between px-3 py-2 text-left hover:bg-slate-800/40 transition-colors"
          >
            <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
              {openSections.scalars ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
              <BarChart3 className="h-3.5 w-3.5 text-cyan-400" />
              <span>Distributions</span>
            </div>
            <span className="text-[10px] text-slate-500 font-mono">
              {numericFacets.length + categoricalFacets.length}
            </span>
          </button>

          {openSections.scalars && (
            <div className="px-3 pb-3 pt-2 space-y-3 border-t border-slate-800/50">
              {/* Categorical Pills (format, media_type) */}
              {categoricalFacets.map((cf) => (
                <div key={cf.field} className="space-y-1">
                  <div className="text-[10px] font-mono font-semibold uppercase text-slate-400">{cf.field}</div>
                  <div className="flex flex-wrap gap-1">
                    {(cf.top_values ?? []).map((b) => {
                      const active = predicates.some(
                        (p) => p.field === cf.field && p.op === "eq" && p.value === b.value,
                      );
                      return (
                        <button
                          key={b.value}
                          onClick={() => {
                            const idx = predicates.findIndex(
                              (p) => p.field === cf.field && p.op === "eq" && p.value === b.value,
                            );
                            if (idx >= 0) onRemovePredicate(idx);
                            else onAddPredicate({ field: cf.field, op: "eq", value: b.value });
                          }}
                          className={`flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-mono transition-all ${
                            active
                              ? "border-cyan-500/60 bg-cyan-950/40 text-cyan-200"
                              : "border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700"
                          }`}
                        >
                          <span>{b.value}</span>
                          <span className="text-[10px] text-slate-500">{b.count}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}

              {/* Numeric Histograms (width, height, filesize, uniqueness...) */}
              {numericFacets.map((nf) => {
                const bins = nf.bins ?? [];
                const maxBin = Math.max(...bins.map((b) => b.count), 1);
                return (
                  <div key={nf.field} className="space-y-1 rounded-lg border border-slate-800/60 bg-slate-950/50 p-2">
                    <div className="flex items-center justify-between text-[11px]">
                      <span className="font-mono font-semibold text-slate-300">{nf.field}</span>
                      {nf.min !== undefined && nf.max !== undefined && (
                        <span className="font-mono text-[10px] text-slate-500">
                          {formatNum(nf.min, nf.field)} – {formatNum(nf.max, nf.field)}
                        </span>
                      )}
                    </div>
                    <div className="flex h-10 items-end gap-[2px] pt-1">
                      {bins.map((bin, bi) => {
                        const hPct = bin.count === 0 ? 4 : Math.max(12, Math.round((bin.count / maxBin) * 100));
                        return (
                          <button
                            key={bi}
                            onClick={() => applyBinRange(nf, bin.low, bin.high)}
                            title={`${nf.field}: ${formatNum(bin.low, nf.field)} – ${formatNum(bin.high, nf.field)} (${bin.count} samples) — Click to filter`}
                            className="flex-1 rounded-t bg-cyan-500/40 hover:bg-cyan-400 transition-colors"
                            style={{ height: `${hPct}%` }}
                          />
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* 4. CUSTOM RULE BUILDER */}
        <div className="rounded-xl border border-slate-800/80 bg-slate-900/30 overflow-hidden">
          <button
            onClick={() => toggleSection("custom")}
            className="flex w-full items-center justify-between px-3 py-2 text-left hover:bg-slate-800/40 transition-colors"
          >
            <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
              {openSections.custom ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
              <SlidersHorizontal className="h-3.5 w-3.5 text-slate-400" />
              <span>Custom Rule</span>
            </div>
          </button>

          {openSections.custom && (
            <div className="p-3 space-y-2 border-t border-slate-800/50">
              <select
                value={activeField?.name ?? ""}
                onChange={(e) => {
                  setField(e.target.value);
                  const nextField = scalarFields.find((f) => f.name === e.target.value);
                  setOp(opsFor(nextField?.type)[0].value);
                }}
                className="w-full rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-1.5 text-xs text-slate-200 font-mono"
              >
                {scalarFields.map((f) => (
                  <option key={f.name} value={f.name}>
                    {f.name} ({f.type ?? "scalar"})
                  </option>
                ))}
              </select>

              <div className="flex gap-1.5">
                <select
                  value={op}
                  onChange={(e) => setOp(e.target.value)}
                  className="w-28 shrink-0 rounded-lg border border-slate-800 bg-slate-950/80 px-2 py-1.5 text-[11px] text-slate-200 font-mono"
                >
                  {ops.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
                <input
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && addPredicate()}
                  placeholder="Value"
                  className="min-w-0 flex-1 rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-1.5 text-xs text-slate-200 font-mono"
                />
              </div>

              <button
                onClick={addPredicate}
                disabled={!activeField || !value.trim()}
                className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-indigo-600 hover:text-white disabled:opacity-40 transition-all"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>Apply Rule</span>
              </button>
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
