import clsx from "clsx";
import type { ReactNode } from "react";

export type Tone = "ok" | "warn" | "bad" | "vio" | "acc" | "mut";
const tones: Record<Tone, string> = {
  ok: "text-ok border-ok/40 bg-ok/10", warn: "text-warn border-warn/40 bg-warn/10", bad: "text-bad border-bad/40 bg-bad/10",
  vio: "text-vio border-vio/40 bg-vio/10", acc: "text-acc border-acc/40 bg-acc/10", mut: "text-mut border-line bg-transparent",
};

export function Badge({ tone = "mut", children, className, title }: { tone?: Tone; children: ReactNode; className?: string; title?: string }) {
  return <span title={title} className={clsx("inline-flex items-center gap-1 rounded-full border px-2 py-px text-[11.5px] leading-[18px] whitespace-nowrap", tones[tone], className)}>{children}</span>;
}

export function toneOf(decision?: string): Tone {
  if (decision === "pass") return "ok";
  if (decision === "mask") return "warn";
  if (decision === "reject") return "bad";
  return "mut";
}

export function Switch({ on, onChange, label, size = "md" }: { on: boolean; onChange: (v: boolean) => void; label?: string; size?: "sm" | "md" }) {
  const w = size === "sm" ? "h-4 w-7" : "h-5 w-9";
  const k = size === "sm" ? "h-3 w-3" : "h-4 w-4";
  const x = size === "sm" ? (on ? "translate-x-3.5" : "translate-x-0.5") : on ? "translate-x-4.5" : "translate-x-0.5";
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} onClick={() => onChange(!on)}
      className={clsx("relative inline-flex shrink-0 cursor-pointer items-center rounded-full border transition-colors", w, on ? "bg-acc/80 border-acc" : "bg-line border-line")}>
      <span className={clsx("inline-block rounded-full bg-white shadow transition-transform", k, x)} />
    </button>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="rounded border border-line bg-ink px-1.5 py-px font-mono text-[11px] text-codefg">{children}</kbd>;
}

export function Code({ children, className }: { children: ReactNode; className?: string }) {
  return <code className={clsx("rounded bg-ink px-1.5 py-px font-mono text-[12px] text-codefg break-all", className)}>{children}</code>;
}

export function Spinner({ className }: { className?: string }) {
  return <span className={clsx("inline-block h-3.5 w-3.5 animate-spin rounded-full border-2 border-line border-t-acc", className)} />;
}

export function fmtUsd(v?: number) {
  return `$${(v ?? 0).toFixed(5)}`;
}
export function fmtMs(v?: number) {
  if (v == null) return "—";
  return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${v} ms`;
}
