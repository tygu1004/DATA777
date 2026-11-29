import { Loader2, ScatterChart, Sparkles, X } from "lucide-react";
import { useState } from "react";
import * as api from "../api/client";
import { thumbnailUrl } from "../api/client";
import { useEmbeddingMap } from "../hooks/useSamples";
import type { EmbeddingPoint, Filter } from "../types";

interface Props {
  embeddingField: string | undefined;
  filter?: Filter;
  nearSample: number | null;
  onSelectSimilar: (sampleId: number) => void;
  onComputedEmbeddings: () => void;
  onClose: () => void;
}

function colorForKey(key: string | null | undefined): string {
  if (!key) return "#818cf8";
  let hash = 0;
  for (let i = 0; i < key.length; i++) hash = (hash * 31 + key.charCodeAt(i)) | 0;
  return `hsl(${Math.abs(hash) % 360}, 82%, 64%)`;
}

export default function EmbeddingsPanel({
  embeddingField,
  filter,
  nearSample,
  onSelectSimilar,
  onComputedEmbeddings,
  onClose,
}: Props) {
  const { data: points = [], isLoading } = useEmbeddingMap(embeddingField, filter, true);
  const [hovered, setHovered] = useState<EmbeddingPoint | null>(null);
  const [colorBy, setColorBy] = useState<"tag" | "label">("tag");
  const [computing, setComputing] = useState(false);

  const handleComputeNow = async () => {
    setComputing(true);
    try {
      const { job_id } = await api.runOperator("compute_visual_embeddings", { field: "visual_emb" });
      await api.pollJob(job_id);
      onComputedEmbeddings();
    } finally {
      setComputing(false);
    }
  };

  return (
    <div className="flex w-96 shrink-0 flex-col border-l border-slate-800/80 bg-[#0b0d15] text-slate-200 select-none z-10">
      {/* Header */}
      <div className="flex h-11 items-center justify-between border-b border-slate-800/60 px-4">
        <div className="flex items-center gap-2">
          <ScatterChart className="h-3.5 w-3.5 text-purple-400" />
          <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            2D Embeddings Space
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          {embeddingField && (
            <select
              value={colorBy}
              onChange={(e) => setColorBy(e.target.value as "tag" | "label")}
              className="rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5 text-[10px] font-mono text-slate-300"
            >
              <option value="tag">Color: Tag</option>
              <option value="label">Color: Label</option>
            </select>
          )}
          <button
            onClick={onClose}
            className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Canvas / Empty State */}
      <div className="flex flex-1 flex-col p-3 min-h-0">
        {!embeddingField ? (
          <div className="flex flex-1 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 p-6 text-center space-y-3">
            <Sparkles className="h-7 w-7 text-purple-400" />
            <div className="space-y-1">
              <div className="text-xs font-semibold text-slate-200">No Embeddings Computed Yet</div>
              <p className="text-[11px] text-slate-400">
                Compute 64-D visual embeddings into Lance to unlock 2D cluster exploration and similarity search.
              </p>
            </div>
            <button
              disabled={computing}
              onClick={handleComputeNow}
              className="flex items-center gap-1.5 rounded-xl bg-purple-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-purple-500 disabled:opacity-50 transition-all"
            >
              {computing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
              <span>{computing ? "Computing…" : "Compute Visual Embeddings"}</span>
            </button>
          </div>
        ) : isLoading ? (
          <div className="flex flex-1 items-center justify-center text-xs text-slate-500">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Projecting 2D PCA…
          </div>
        ) : (
          <div className="relative flex-1 rounded-xl border border-slate-800/80 bg-[#07080d] overflow-hidden">
            {/* Subtle Grid Lines */}
            <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(#1e293b_1px,transparent_1px)] [background-size:20px_20px] opacity-40" />

            <svg className="h-full w-full p-4" viewBox="-4 -4 108 108">
              {points.map((pt) => {
                const key = colorBy === "tag" ? pt.tag : pt.label;
                const fill = colorForKey(key);
                const isActive = nearSample === pt.id || hovered?.id === pt.id;
                return (
                  <circle
                    key={pt.id}
                    cx={pt.x * 100}
                    cy={(1 - pt.y) * 100}
                    r={isActive ? 3.2 : 1.9}
                    fill={fill}
                    fillOpacity={isActive ? 1 : 0.82}
                    stroke={isActive ? "#ffffff" : "none"}
                    strokeWidth={isActive ? 0.8 : 0}
                    className="cursor-pointer transition-all"
                    onMouseEnter={() => setHovered(pt)}
                    onMouseLeave={() => setHovered((prev) => (prev?.id === pt.id ? null : prev))}
                    onClick={() => onSelectSimilar(pt.id)}
                  />
                );
              })}
            </svg>

            {/* Hover Preview Card */}
            {hovered && (
              <div className="pointer-events-none absolute bottom-2.5 left-2.5 right-2.5 flex items-center gap-2.5 rounded-xl border border-slate-700/80 bg-slate-950/95 p-2 shadow-xl backdrop-blur-md">
                <img
                  src={thumbnailUrl(hovered.id)}
                  alt={hovered.filename}
                  className="h-11 w-11 rounded-lg object-cover border border-slate-800"
                />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-xs font-semibold text-slate-100">{hovered.filename}</div>
                  <div className="font-mono text-[10px] text-slate-400">
                    Sample #{hovered.id} · Click to sort by similarity
                  </div>
                  <div className="flex gap-1 mt-0.5">
                    {hovered.tag && (
                      <span className="rounded bg-indigo-500/20 px-1.5 py-0.2 text-[9px] text-indigo-300">
                        #{hovered.tag}
                      </span>
                    )}
                    {hovered.label && (
                      <span className="rounded bg-emerald-500/20 px-1.5 py-0.2 text-[9px] text-emerald-300">
                        {hovered.label}
                      </span>
                    )}
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {embeddingField && (
          <div className="mt-2 flex items-center justify-between text-[10px] font-mono text-slate-500">
            <span>Field: {embeddingField} (PCA 2D)</span>
            <span>{points.length} samples</span>
          </div>
        )}
      </div>
    </div>
  );
}
