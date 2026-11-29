import {
  CheckCircle2,
  Command,
  Loader2,
  Play,
  Search,
  Sparkles,
  Terminal,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import * as api from "../api/client";
import { useOperators } from "../hooks/useSamples";
import type { Job, OperatorDef } from "../types";

interface Props {
  isOpen: boolean;
  onClose: () => void;
  onCompleted: () => void;
}

export default function OperatorModal({ isOpen, onClose, onCompleted }: Props) {
  const { data: operators = [] } = useOperators();
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [paramValues, setParamValues] = useState<Record<string, string | number>>({});
  const [runningJob, setRunningJob] = useState<Job | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const filtered = useMemo(() => {
    if (!query.trim()) return operators;
    const q = query.toLowerCase();
    return operators.filter(
      (op) =>
        op.name.toLowerCase().includes(q) ||
        op.description.toLowerCase().includes(q) ||
        op.category.toLowerCase().includes(q),
    );
  }, [operators, query]);

  const activeOp: OperatorDef | undefined = useMemo(
    () => filtered.find((o) => o.id === selectedId) ?? filtered[0],
    [filtered, selectedId],
  );

  useEffect(() => {
    if (!activeOp) return;
    const defaults: Record<string, string | number> = {};
    activeOp.params.forEach((p) => {
      defaults[p.name] = p.default;
    });
    setParamValues(defaults);
    setRunningJob(null);
    setErrorMsg(null);
  }, [activeOp?.id]);

  if (!isOpen) return null;

  const execute = async () => {
    if (!activeOp) return;
    setErrorMsg(null);
    try {
      const { job_id } = await api.runOperator(activeOp.id, paramValues);
      const finished = await api.pollJob(job_id, setRunningJob);
      setRunningJob(finished);
      if (finished.status === "succeeded") {
        onCompleted();
      } else if (finished.error) {
        setErrorMsg(finished.error);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-md animate-in fade-in duration-150"
      onClick={onClose}
    >
      <div
        className="relative flex h-[520px] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-[#0c0e17] shadow-2xl shadow-black/90"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Top Search Bar */}
        <div className="flex h-13 shrink-0 items-center gap-3 border-b border-slate-800 bg-slate-950/80 px-4">
          <Search className="h-4 w-4 text-indigo-400 shrink-0" />
          <input
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search operators (Embeddings, Uniqueness, Near-Duplicates, Train/Val Split)…"
            className="flex-1 bg-transparent text-sm text-slate-100 placeholder:text-slate-500 focus:outline-none"
          />
          <span className="hidden sm:inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
            <Command className="h-2.5 w-2.5" />K
          </span>
          <button
            onClick={onClose}
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Split Body */}
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* Left Operator List */}
          <div className="w-72 shrink-0 border-r border-slate-800 bg-slate-950/40 p-2.5 overflow-y-auto space-y-1">
            {filtered.map((op) => {
              const active = activeOp?.id === op.id;
              return (
                <button
                  key={op.id}
                  onClick={() => setSelectedId(op.id)}
                  className={`w-full rounded-xl border p-2.5 text-left transition-all ${
                    active
                      ? "border-indigo-500/50 bg-indigo-950/40 text-indigo-100"
                      : "border-transparent hover:bg-slate-900/70 text-slate-300"
                  }`}
                >
                  <div className="text-[10px] font-mono uppercase tracking-wider text-indigo-400">
                    {op.category}
                  </div>
                  <div className="text-xs font-semibold mt-0.5">{op.name}</div>
                  <div className="text-[11px] text-slate-400 line-clamp-2 mt-0.5">{op.description}</div>
                </button>
              );
            })}
          </div>

          {/* Right Configuration & Execution Pane */}
          <div className="flex flex-1 flex-col justify-between p-5 overflow-y-auto">
            {activeOp ? (
              <div className="space-y-4">
                <div>
                  <div className="flex items-center gap-2">
                    <Sparkles className="h-4 w-4 text-indigo-400" />
                    <h3 className="text-sm font-semibold text-slate-100">{activeOp.name}</h3>
                  </div>
                  <p className="mt-1 text-xs text-slate-400 leading-relaxed">{activeOp.description}</p>
                </div>

                {/* Parameters Form */}
                <div className="space-y-3 rounded-xl border border-slate-800/80 bg-slate-900/40 p-3.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                    <Terminal className="h-3.5 w-3.5" />
                    <span>Parameters</span>
                  </div>
                  {activeOp.params.map((p) => (
                    <div key={p.name} className="space-y-1">
                      <label className="block text-xs font-medium text-slate-300">{p.label}</label>
                      <input
                        type={p.type === "number" ? "number" : "text"}
                        step={p.type === "number" ? "0.01" : undefined}
                        value={paramValues[p.name] ?? p.default}
                        onChange={(e) =>
                          setParamValues((prev) => ({
                            ...prev,
                            [p.name]: p.type === "number" ? Number(e.target.value) : e.target.value,
                          }))
                        }
                        className="w-full rounded-lg border border-slate-800 bg-slate-950 px-3 py-1.5 text-xs font-mono text-slate-200 focus:border-indigo-500 focus:outline-none"
                      />
                    </div>
                  ))}
                </div>

                {/* Live Status / Result */}
                {runningJob && (
                  <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3 text-xs space-y-1.5">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-200 flex items-center gap-1.5">
                        {runningJob.status === "succeeded" ? (
                          <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                        ) : (
                          <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
                        )}
                        Status: {runningJob.status}
                      </span>
                      {runningJob.progress.total ? (
                        <span className="font-mono text-[11px] text-slate-400">
                          {runningJob.progress.processed} / {runningJob.progress.total}
                        </span>
                      ) : null}
                    </div>
                    {runningJob.result !== undefined && (
                      <pre className="mt-1 rounded bg-slate-900 p-2 font-mono text-[11px] text-emerald-300 overflow-x-auto">
                        {JSON.stringify(runningJob.result, null, 2)}
                      </pre>
                    )}
                  </div>
                )}

                {errorMsg && (
                  <div className="rounded-xl border border-red-500/40 bg-red-950/30 p-3 text-xs text-red-300">
                    {errorMsg}
                  </div>
                )}
              </div>
            ) : (
              <div className="text-xs text-slate-500">No matching operators.</div>
            )}

            <div className="flex items-center justify-end gap-2 pt-4 border-t border-slate-800/80">
              <button
                onClick={onClose}
                className="rounded-xl border border-slate-800 px-3.5 py-2 text-xs font-medium text-slate-300 hover:bg-slate-800"
              >
                Close
              </button>
              <button
                disabled={!activeOp || runningJob?.status === "running"}
                onClick={execute}
                className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-semibold text-white shadow-lg shadow-indigo-950/60 hover:bg-indigo-500 disabled:opacity-40 transition-all"
              >
                <Play className="h-3.5 w-3.5" />
                <span>Execute Operator</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
