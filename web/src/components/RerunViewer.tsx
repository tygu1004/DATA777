import { Box, Loader2, PanelLeft } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { rerunSampleUrl } from "../api/client";

interface Props {
  sampleId: number;
  minConfidence?: number;
}

export default function RerunViewer({ sampleId, minConfidence = 0 }: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<import("@rerun-io/web-viewer").WebViewer | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [errorText, setErrorText] = useState<string>("");
  const [panelsExpanded, setPanelsExpanded] = useState(false);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    let cancelled = false;
    let instance: import("@rerun-io/web-viewer").WebViewer | null = null;

    setStatus("loading");
    setErrorText("");

    (async () => {
      try {
        const [{ WebViewer }, rrdRes] = await Promise.all([
          import("@rerun-io/web-viewer"),
          fetch(rerunSampleUrl(sampleId, minConfidence)),
        ]);
        if (cancelled) return;
        if (!rrdRes.ok) {
          throw new Error(`Failed to load 3D scene (${rrdRes.status})`);
        }
        const rrdBytes = new Uint8Array(await rrdRes.arrayBuffer());
        if (cancelled) return;

        instance = new WebViewer();
        viewerRef.current = instance;

        await instance.start(null, el, {
          width: "100%",
          height: "100%",
          theme: "dark",
          hideWelcomeScreen: true,
          checkForUpdatesOnStartup: false,
          analytics: "off",
        });
        if (cancelled) {
          instance.stop();
          return;
        }

        instance.overridePanelState("top", "hidden");
        instance.overridePanelState("blueprint", "collapsed");
        instance.overridePanelState("selection", "collapsed");
        instance.overridePanelState("time", "expanded");

        const channel = instance.openChannel("data777_scene");
        channel.sendRrd(rrdBytes);
        setStatus("ready");
      } catch (err) {
        if (!cancelled) {
          setErrorText(err instanceof Error ? err.message : String(err));
          setStatus("error");
        }
      }
    })();

    return () => {
      cancelled = true;
      viewerRef.current = null;
      if (instance) {
        try {
          instance.stop();
        } catch {
          // ignore cleanup errors on rapid unmount
        }
      }
    };
  }, [sampleId, minConfidence]);

  const toggleInternalPanels = () => {
    const v = viewerRef.current;
    if (!v) return;
    const next = !panelsExpanded;
    setPanelsExpanded(next);
    v.overridePanelState("blueprint", next ? "expanded" : "collapsed");
    v.overridePanelState("selection", next ? "expanded" : "collapsed");
  };

  return (
    <div className="relative flex h-full w-full flex-col overflow-hidden bg-[#07090f]">
      {/* Subtle Top Overlay Controls for Rerun Panels */}
      {status === "ready" && (
        <div className="absolute right-3 top-2.5 z-20 flex items-center gap-1.5">
          <button
            onClick={toggleInternalPanels}
            title="Toggle Rerun Blueprint & Entity Inspector Panels"
            className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium backdrop-blur-md transition-all ${
              panelsExpanded
                ? "border-cyan-500/50 bg-cyan-950/70 text-cyan-200"
                : "border-slate-700/80 bg-slate-950/75 text-slate-300 hover:text-white"
            }`}
          >
            <PanelLeft className="h-3 w-3 text-cyan-400" />
            <span>{panelsExpanded ? "Hide Tree" : "Scene Tree"}</span>
          </button>
        </div>
      )}

      {/* Loading / Error Overlays */}
      {status === "loading" && (
        <div className="pointer-events-none absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-[#07090f]/90 text-slate-300">
          <Loader2 className="h-6 w-6 animate-spin text-cyan-400" />
          <div className="flex items-center gap-1.5 text-xs font-medium">
            <Box className="h-3.5 w-3.5 text-cyan-400" />
            <span>Streaming 3D LiDAR + Multi-Camera Scene into Rerun WebGPU…</span>
          </div>
        </div>
      )}

      {status === "error" && (
        <div className="absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-[#07090f] p-6 text-center">
          <div className="text-xs font-semibold text-red-400">Failed to initialize Rerun 3D Viewer</div>
          <div className="font-mono text-[11px] text-slate-400">{errorText}</div>
        </div>
      )}

      {/* Rerun WebGPU / WebGL Canvas Mount */}
      <div ref={containerRef} className="h-full w-full flex-1" />
    </div>
  );
}
