export type Who = { name: string; roles: string[] };
export type Session = {
  user: Who | null; console: string; llm: string;
  slo: { target_ms: number; goal: number; window: number };
  stt: { model: string; location: string }; tts: { voice: string };
};
export type Timing = { stage: string; ms: number; detail?: string };
export type TurnRow = {
  id: number; at: string; who: string; roles: string[]; source: string; transcript: string | null; preamble: string | null; answer: string | null; answer_audio_ms: number | null; error: string | null;
  barged: boolean; audio_ms: number | null; stt_ms: number | null; think_ms: number | null; tts_first_ms: number | null; ttfa_ms: number | null;
  total_ms: number | null; timings: Timing[]; tools: { name: string; ms?: number }[];
};
export type Slo = { turns: number; good: number; ratio: number | null; p50: number | null; p95: number | null; answer_p50: number | null; target_ms: number; goal: number; budget_left: number | null };

export async function api<T>(path: string): Promise<T> {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json() as Promise<T>;
}
export const getSession = () => api<Session>("/api/session");
export const getTurns = () => api<{ turns: TurnRow[] }>("/api/turns");
export const getSlo = () => api<Slo>("/api/slo");
export const ms = (v?: number | null) => (v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v} ms`);
