import { useState } from "react";
import { Pause, Play, Terminal } from "lucide-react";

const LEVELS = ["ALL", "INFO", "WARN", "ERROR"];
const LEVEL_COLOR = { INFO: "text-sky-400", WARN: "text-amber-400", ERROR: "text-red-400" };

export default function LogFeed({ logs }) {
  const [level, setLevel] = useState("ALL");
  const [paused, setPaused] = useState(null);
  const source = paused || logs;
  const rows = source.filter((l) => level === "ALL" || l.level === level);

  return (
    <section className="panel p-5 h-full flex flex-col" data-testid="live-log-panel">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-lg font-bold tracking-tight flex items-center gap-2"><Terminal size={16} className="text-rose-500" /> Live logs</h2>
        <button onClick={() => setPaused(paused ? null : logs)} data-testid="log-pause-toggle"
          className="flex items-center gap-1 text-xs rounded-full border border-slate-700 px-3 py-1 hover:bg-slate-800 transition-colors">
          {paused ? <><Play size={12} /> Resume</> : <><Pause size={12} /> Pause</>}
        </button>
      </div>
      <div className="flex gap-1 mb-3">
        {LEVELS.map((l) => (
          <button key={l} onClick={() => setLevel(l)} data-testid={`log-level-${l.toLowerCase()}`}
            className={`text-[11px] mono rounded px-2 py-0.5 transition-colors ${level === l ? "bg-rose-600 text-white" : "text-slate-400 hover:bg-slate-800"}`}>{l}</button>
        ))}
      </div>
      <div className="bg-[#030712] border border-slate-800 rounded-xl mono text-xs p-4 h-[380px] overflow-y-auto scroll-thin space-y-1.5" data-testid="log-feed">
        {rows.map((l) => (
          <div key={l.id} className="rise leading-relaxed">
            <span className="text-slate-600">{new Date(l.ts).toLocaleTimeString()}</span>{" "}
            <span className={LEVEL_COLOR[l.level]}>{l.level}</span>{" "}
            <span className="text-slate-300 break-words">{l.msg}</span>
          </div>
        ))}
        {!rows.length && <p className="text-slate-600" data-testid="logs-empty-state">$ waiting for bot activity…</p>}
      </div>
    </section>
  );
}
