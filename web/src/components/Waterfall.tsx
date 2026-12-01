import clsx from "clsx";
import type { Timing } from "../api";
import { ms } from "../api";

const COLOR: Record<string, string> = { "stt final": "bg-acc", "mcp tools/list": "bg-soft/60", llm: "bg-vio", tool: "bg-ok", "tts first audio": "bg-warn" };

/** Where the time to first audio went: stages laid end to end, scaled to the turn. */
export function Waterfall({ timings, ttfa, target }: { timings: Timing[]; ttfa?: number | null; target: number }) {
  const total = Math.max(ttfa ?? 0, timings.reduce((a, t) => a + t.ms, 0), 1);
  const scale = Math.max(total, target) * 1.04;
  let x = 0;
  return (
    <div className="mt-2">
      <div className="relative h-5 w-full overflow-hidden rounded-md bg-ink/60">
        {timings.map((t, i) => {
          const left = (x / scale) * 100;
          const w = Math.max(0.6, (t.ms / scale) * 100);
          x += t.ms;
          return <div key={i} title={`${t.stage} ${t.detail ?? ""} · ${ms(t.ms)}`} className={clsx("absolute top-0 h-full border-r border-bg/70", COLOR[t.stage] ?? "bg-mut")} style={{ left: `${left}%`, width: `${w}%` }} />;
        })}
        <div className="absolute top-0 h-full border-l-2 border-dashed border-bad" style={{ left: `${(target / scale) * 100}%` }} title={`SLO ${ms(target)}`} />
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11.5px] text-mut">
        {timings.map((t, i) => (
          <span key={i} className="inline-flex items-center gap-1"><span className={clsx("inline-block h-2 w-2 rounded-sm", COLOR[t.stage] ?? "bg-mut")} />{t.stage === "tool" ? t.detail : t.stage === "tts first audio" ? `tts (${t.detail})` : t.stage} {ms(t.ms)}</span>
        ))}
        <span className="text-bad">┆ SLO {ms(target)}</span>
      </div>
    </div>
  );
}
