import clsx from "clsx";
import { AudioLines, Gauge, KeyRound, Mic, MicOff, Moon, Play, Sun, Wrench } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { getSession, getSlo, getTurns, ms } from "./api";
import type { Session, Slo, Timing, TurnRow } from "./api";
import { Mic as MicIn, Player } from "./audio";
import { Badge, Code } from "./components/ui";
import { Waterfall } from "./components/Waterfall";

type Bubble = {
  id: number; you: string; interim: boolean; stt_ms?: number; tools: { name: string; ms?: number; text?: string }[];
  preamble?: string; answer?: string; ttfa?: number | null; answerAt?: number | null; timings?: Timing[]; error?: string; barged?: boolean; turnId?: number;
};
type Phase = "idle" | "listening" | "thinking" | "speaking";

export default function App() {
  const [session, setSession] = useState<Session | undefined>();
  const [theme, setTheme] = useState<"dark" | "light">(() => { try { return localStorage.getItem("theme") === "light" ? "light" : "dark"; } catch { return "dark"; } });
  useEffect(() => { document.documentElement.classList.toggle("dark", theme === "dark"); try { localStorage.setItem("theme", theme); } catch { /* */ } }, [theme]);
  useEffect(() => { getSession().then(setSession).catch(() => setSession(undefined)); }, []);

  if (!session) return <div className="grid h-full place-items-center text-mut">loading…</div>;
  if (!session.user) {
    return (
      <div className="grid h-full place-items-center p-6">
        <div className="rise w-full max-w-[540px] rounded-2xl border border-line bg-card p-8">
          <div className="flex items-center gap-3"><AudioLines className="h-6 w-6 text-acc" /><h1 className="m-0 text-2xl font-semibold">Voice ops</h1></div>
          <p className="text-soft">Talk to the platform. Push to talk; your words are transcribed as you speak, the assistant reads the cluster through the MCP gateway <b>as you</b>, and answers out loud. What your role cannot do, it cannot do either.</p>
          <a href="/login" className="inline-flex items-center gap-2 rounded-xl bg-acc px-5 py-2.5 font-semibold text-white no-underline"><KeyRound className="h-4 w-4" /> Sign in with Keycloak</a>
        </div>
      </div>
    );
  }
  return (
    <div className="min-h-full bg-bg">
      <header className="flex items-center gap-3 border-b border-line bg-side px-5 py-3">
        <span className="flex items-center gap-2 text-[16px] font-semibold"><AudioLines className="h-5 w-5 text-acc" /> Voice ops</span>
        <span className="text-[12px] text-mut">AI platform · project 6 · speech in, speech out, as you</span>
        <span className="ml-auto text-[13px] text-soft">{session.user.name} {session.user.roles.map((r) => <Badge key={r} tone={r === "mcp-admin" ? "vio" : "acc"} className="ml-1">{r}</Badge>)}</span>
        <button className="rounded-lg p-1.5 text-mut hover:text-fg" onClick={() => setTheme(theme === "dark" ? "light" : "dark")} aria-label="theme">{theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}</button>
        <a href="/logout" className="text-[13px] text-mut">sign out</a>
      </header>
      <Main session={session} />
    </div>
  );
}

function Main({ session }: { session: Session }) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [bubbles, setBubbles] = useState<Bubble[]>([]);
  const [level, setLevel] = useState(0);
  const [err, setErr] = useState("");
  const [connected, setConnected] = useState(false);
  const ws = useRef<WebSocket | null>(null);
  const mic = useRef(new MicIn());
  const player = useRef<Player | null>(null);
  const seq = useRef(0);
  const holding = useRef(false);
  const scroller = useRef<HTMLDivElement>(null);

  const update = (f: (b: Bubble) => Bubble) => setBubbles((bs) => (bs.length ? [...bs.slice(0, -1), f(bs[bs.length - 1])] : bs));

  const connect = useCallback(() => {
    const s = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    s.binaryType = "arraybuffer";
    s.onopen = () => setConnected(true);
    s.onclose = () => { setConnected(false); setTimeout(connect, 1500); };
    s.onmessage = (e) => {
      if (e.data instanceof ArrayBuffer) { player.current?.play(e.data); setPhase("speaking"); return; }
      const m = JSON.parse(e.data);
      if (m.type === "interim") update((b) => ({ ...b, you: m.text }));
      else if (m.type === "transcript") { update((b) => ({ ...b, you: m.text, interim: false, stt_ms: m.stt_ms })); setPhase("thinking"); }
      else if (m.type === "tool_call") update((b) => ({ ...b, tools: [...b.tools, { name: m.name }] }));
      else if (m.type === "tool_result") update((b) => ({ ...b, tools: b.tools.map((t, i) => (i === b.tools.length - 1 ? { ...t, ms: m.ms, text: m.text } : t)) }));
      else if (m.type === "answer") update((b) => ({ ...b, answer: m.text }));
      else if (m.type === "preamble") update((b) => ({ ...b, preamble: m.text }));
      else if (m.type === "answer_audio") update((b) => ({ ...b, answerAt: m.ms }));
      else if (m.type === "first_audio") update((b) => ({ ...b, ttfa: m.ttfa_ms }));
      else if (m.type === "saved") update((b) => ({ ...b, turnId: m.id, timings: m.timings, ttfa: m.ttfa_ms ?? b.ttfa, barged: m.barged }));
      else if (m.type === "error") { update((b) => ({ ...b, error: m.error })); setPhase("idle"); }
      else if (m.type === "done") setPhase("idle");
      else if (m.type === "audio_end" && !player.current?.speaking) setPhase("idle");
    };
    ws.current = s;
  }, []);

  useEffect(() => {
    player.current = new Player();
    player.current.onIdle = () => setPhase((p) => (p === "speaking" ? "idle" : p));
    mic.current.onFrame = (pcm) => { if (ws.current?.readyState === 1) ws.current.send(pcm); };
    mic.current.onLevel = (v) => setLevel(v);
    connect();
    return () => ws.current?.close();
  }, [connect]);

  useEffect(() => { scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" }); }, [bubbles]);

  const down = useCallback(async () => {
    if (holding.current || ws.current?.readyState !== 1) return;
    holding.current = true;
    setErr("");
    try {
      await player.current?.resume();
      if (player.current?.speaking) player.current.flush(); // barge-in
      ws.current.send(JSON.stringify({ type: "start" }));
      await mic.current.start();
      seq.current += 1;
      setBubbles((bs) => [...bs.slice(-12), { id: seq.current, you: "", interim: true, tools: [] }]);
      setPhase("listening");
    } catch (e) {
      holding.current = false;
      setErr(`microphone: ${(e as Error).message}`);
    }
  }, []);
  const up = useCallback(() => {
    if (!holding.current) return;
    holding.current = false;
    setTimeout(() => { mic.current.stop(); ws.current?.send(JSON.stringify({ type: "stop" })); }, 250); // keep the last syllable
    setPhase("thinking");
  }, []);

  useEffect(() => {
    const kd = (e: KeyboardEvent) => { if (e.code === "Space" && !e.repeat && (e.target as HTMLElement).tagName !== "INPUT") { e.preventDefault(); down(); } };
    const ku = (e: KeyboardEvent) => { if (e.code === "Space") { e.preventDefault(); up(); } };
    window.addEventListener("keydown", kd);
    window.addEventListener("keyup", ku);
    return () => { window.removeEventListener("keydown", kd); window.removeEventListener("keyup", ku); };
  }, [down, up]);

  const ring = phase === "listening" ? Math.min(1, level * 3) : phase === "speaking" ? 0.5 : 0;
  return (
    <div className="mx-auto grid max-w-[1320px] gap-5 px-5 py-5 lg:grid-cols-[1fr_400px]">
      <section className="flex min-h-[620px] flex-col rounded-2xl border border-line bg-card">
        <div ref={scroller} className="flex-1 space-y-4 overflow-auto p-5" style={{ maxHeight: 540 }}>
          {bubbles.length === 0 && <div className="pt-16 text-center text-mut">Hold the button (or the space bar) and ask, for example:<br /><i>“How many pods are restarting in demo apps?”</i> · <i>“Any errors in the last hour?”</i> · <i>“Restart shop web.”</i></div>}
          {bubbles.map((b) => <Exchange key={b.id} b={b} target={session.slo.target_ms} />)}
        </div>
        <div className="flex items-center gap-5 border-t border-line p-5">
          <button onMouseDown={down} onMouseUp={up} onMouseLeave={up} onTouchStart={(e) => { e.preventDefault(); down(); }} onTouchEnd={up}
            aria-label="push to talk" id="ptt"
            className={clsx("relative grid h-20 w-20 shrink-0 place-items-center rounded-full border-2 transition-colors", phase === "listening" ? "border-bad bg-bad/20 text-bad" : "border-acc bg-acc/15 text-acc")}
            style={{ boxShadow: `0 0 0 ${4 + ring * 18}px color-mix(in srgb, var(--${phase === "listening" ? "bad" : "acc"}) ${Math.round(18 + ring * 30)}%, transparent)` }}>
            {phase === "listening" ? <Mic className="h-8 w-8" /> : <Mic className="h-8 w-8" />}
          </button>
          <div className="min-w-0 flex-1">
            <div className="text-[15px] font-semibold">{{ idle: "Hold to talk", listening: "Listening… release to send", thinking: "Thinking…", speaking: "Speaking (talk to interrupt)" }[phase]}</div>
            <div className="text-[12.5px] text-mut">space bar works too · {connected ? <span className="text-ok">connected</span> : <span className="text-bad">reconnecting…</span>}{err && <span className="ml-2 text-bad">{err}</span>}</div>
          </div>
          {!connected && <MicOff className="h-5 w-5 text-bad" />}
        </div>
      </section>
      <aside className="space-y-4">
        <SloCard target={session.slo.target_ms} goal={session.slo.goal} window={session.slo.window} />
        <div className="rounded-2xl border border-line bg-card p-4 text-[13px]">
          <div className="mb-2 flex items-center gap-2 font-semibold text-[15px]"><Wrench className="h-4 w-4 text-ok" /> Pipeline</div>
          <Row k="speech in" v={<>Speech-to-Text v2 · <Code>{session.stt.model}</Code> + phrase hints · streaming</>} />
          <Row k="thinking" v={<>LLM door · <Code>{session.llm}</Code> · tools via the MCP gateway</>} />
          <Row k="speech out" v={<>Text-to-Speech · <Code>{session.tts.voice}</Code> · streaming PCM</>} />
          <Row k="identity" v={<>your token: <b>{session.user!.name}</b> ({session.user!.roles.join(", ") || "no mcp role"})</>} />
        </div>
        <Recent />
      </aside>
    </div>
  );
}

function Row({ k, v }: { k: string; v: React.ReactNode }) {
  return <div className="flex gap-2 py-0.5"><span className="w-[84px] shrink-0 text-mut">{k}</span><span className="text-soft">{v}</span></div>;
}

function Exchange({ b, target }: { b: Bubble; target: number }) {
  return (
    <div className="rise space-y-2">
      <div className="ml-auto w-fit max-w-[80%] rounded-2xl rounded-br-sm bg-user px-4 py-2.5">
        <div className={clsx("text-[15px]", b.interim && "italic text-soft")}>{b.you || "…"}</div>
        {b.stt_ms != null && <div className="mt-0.5 text-right text-[11.5px] text-mut">final transcript {ms(b.stt_ms)} after release</div>}
      </div>
      {b.preamble && <div className="w-fit max-w-[88%] rounded-2xl rounded-bl-sm border border-dashed border-line px-4 py-1.5 text-[14px] italic text-soft">{b.preamble} <span className="text-[11.5px] not-italic text-mut">· said while the tool runs</span></div>}
      {b.tools.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {b.tools.map((t, i) => <Badge key={i} tone={t.text?.includes("APPROVAL REQUIRED") ? "warn" : t.text?.match(/error|forbidden|denied|not permitted/i) ? "bad" : "ok"} title={t.text}>{t.name}{t.ms != null && ` · ${ms(t.ms)}`}</Badge>)}
        </div>
      )}
      {(b.answer || b.error) && (
        <div className="w-fit max-w-[88%] rounded-2xl rounded-bl-sm border border-line bg-bg px-4 py-2.5">
          {b.answer && <div className="text-[15px]">{b.answer}</div>}
          {b.error && <div className="text-[13px] text-bad">{b.error}</div>}
          <div className="mt-1 flex flex-wrap items-center gap-2 text-[12px] text-mut">
            {b.ttfa != null && <Badge tone={b.ttfa <= target ? "ok" : "bad"}>first audio {ms(b.ttfa)}</Badge>}
            {b.answerAt != null && b.answerAt !== b.ttfa && <Badge tone="mut">answer audio {ms(b.answerAt)}</Badge>}
            {b.barged && <Badge tone="warn">interrupted</Badge>}
            {b.turnId && <a className="inline-flex items-center gap-1 text-acc no-underline" href={`/api/turns/${b.turnId}/audio?which=reply`} target="_blank"><Play className="h-3 w-3" /> replay</a>}
          </div>
          {b.timings && <Waterfall timings={b.timings} ttfa={b.ttfa} target={target} />}
        </div>
      )}
    </div>
  );
}

function SloCard({ target, goal, window }: { target: number; goal: number; window: number }) {
  const [s, setS] = useState<Slo | null>(null);
  useEffect(() => {
    const load = () => getSlo().then(setS).catch(() => {});
    load();
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, []);
  const ok = s?.ratio == null || s.ratio >= goal;
  return (
    <div className="rounded-2xl border border-line bg-card p-4">
      <div className="mb-2 flex items-center gap-2 text-[15px] font-semibold"><Gauge className="h-4 w-4 text-warn" /> SLO · time to first audio</div>
      <div className="text-[12.5px] text-mut">{Math.round(goal * 100)}% of turns hear the first word within {ms(target)} of releasing the button · last {window} turns</div>
      <div className="mt-3 grid grid-cols-3 gap-2 text-center">
        <Stat k="p50" v={ms(s?.p50 == null ? null : Math.round(s.p50))} />
        <Stat k="p95" v={ms(s?.p95 == null ? null : Math.round(s.p95))} />
        <Stat k="good" v={s ? `${s.good}/${s.turns}` : "—"} tone={ok ? "text-ok" : "text-bad"} />
      </div>
      <div className="mt-2 text-[12px] text-mut">the answer itself (after the preamble): p50 {ms(s?.answer_p50 == null ? null : Math.round(s.answer_p50))}</div>
      {s?.budget_left != null && (
        <div className="mt-3">
          <div className="mb-1 flex justify-between text-[12px] text-mut"><span>error budget left</span><span>{Math.round(s.budget_left * 100)}%</span></div>
          <div className="h-2 overflow-hidden rounded-full bg-ink"><div className={clsx("h-full", s.budget_left > 0.3 ? "bg-ok" : s.budget_left > 0 ? "bg-warn" : "bg-bad")} style={{ width: `${Math.round(s.budget_left * 100)}%` }} /></div>
        </div>
      )}
    </div>
  );
}

function Stat({ k, v, tone }: { k: string; v: string; tone?: string }) {
  return <div className="rounded-xl border border-line bg-bg py-2"><div className={clsx("text-[18px] font-semibold", tone)}>{v}</div><div className="text-[11.5px] text-mut">{k}</div></div>;
}

function Recent() {
  const [rows, setRows] = useState<TurnRow[]>([]);
  useEffect(() => {
    const load = () => getTurns().then((r) => setRows(r.turns)).catch(() => {});
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);
  return (
    <div className="rounded-2xl border border-line bg-card p-4">
      <div className="mb-2 text-[15px] font-semibold">Recent turns <span className="text-[12px] font-normal text-mut">everyone, incl. the synthetic probe</span></div>
      <div className="max-h-[280px] overflow-auto">
        <table className="w-full text-[12.5px]"><tbody>
          {rows.slice(0, 14).map((r) => (
            <tr key={r.id} className="border-t border-line align-top">
              <td className="py-1 pr-2 text-mut">{new Date(r.at).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata" })}</td>
              <td className="pr-2">{r.who}{r.source === "probe" && <span className="ml-1 text-mut">(probe)</span>}</td>
              <td className="pr-2 text-soft">{(r.transcript || "").slice(0, 38)}{(r.transcript || "").length > 38 ? "…" : ""}</td>
              <td className={clsx("whitespace-nowrap text-right", r.error ? "text-bad" : r.barged ? "text-warn" : "text-fg")}>{r.error ? "error" : r.barged ? "barged" : ms(r.ttfa_ms)}</td>
            </tr>
          ))}
        </tbody></table>
      </div>
    </div>
  );
}
