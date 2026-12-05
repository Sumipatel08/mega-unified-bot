import { useMemo, useState } from "react";
import { Search } from "lucide-react";

const MODES = ["all", "replace", "swap"];
const STATUS_COLOR = { done: "text-emerald-400 bg-emerald-400/10", partial: "text-amber-400 bg-amber-400/10", failed: "text-red-400 bg-red-400/10" };

export default function JobsTable({ jobs }) {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("all");
  const rows = useMemo(() => jobs.filter((j) =>
    (mode === "all" || j.mode === mode) &&
    `${j.username} ${j.folder} ${j.args}`.toLowerCase().includes(q.toLowerCase())
  ), [jobs, q, mode]);

  return (
    <section className="panel p-5 h-full" data-testid="recent-jobs-panel">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <h2 className="text-lg font-bold tracking-tight">Recent rename jobs</h2>
        <div className="flex gap-2">
          <label className="flex items-center gap-2 rounded-full border border-slate-700 px-3 py-1.5 focus-within:border-cyan-500 transition-colors">
            <Search size={13} className="text-slate-500" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search user / folder"
              className="bg-transparent text-sm outline-none w-36" data-testid="search-jobs-input" />
          </label>
          <select value={mode} onChange={(e) => setMode(e.target.value)} data-testid="filter-mode-select"
            className="rounded-full border border-slate-700 bg-[#0F172A] px-3 py-1.5 text-sm outline-none">
            {MODES.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </div>
      </div>
      <div className="overflow-x-auto scroll-thin">
        <table className="w-full text-sm" data-testid="recent-jobs-table">
          <thead>
            <tr className="text-left text-xs uppercase tracking-wider text-slate-500 border-b border-slate-800">
              {["User", "Mode", "Folder", "Files", "Speed", "Time", "Status"].map((h) => <th key={h} className="py-2 pr-4 font-semibold">{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map((j) => (
              <tr key={j.id} className="border-b border-slate-800/60 hover:bg-slate-800/30 transition-colors" data-testid={`job-row-${j.id}`}>
                <td className="py-2.5 pr-4 text-slate-200">@{j.username}</td>
                <td className="py-2.5 pr-4"><span className="mono text-xs text-cyan-300 bg-cyan-400/10 rounded px-2 py-0.5">{j.mode}</span></td>
                <td className="py-2.5 pr-4 mono text-xs text-slate-400 max-w-[180px] truncate" title={j.folder}>{j.folder}</td>
                <td className="py-2.5 pr-4 mono">{j.ok}/{j.total}</td>
                <td className="py-2.5 pr-4 mono text-emerald-300">{j.speed}</td>
                <td className="py-2.5 pr-4 mono text-slate-400">{j.duration}s</td>
                <td className="py-2.5"><span className={`text-xs font-semibold rounded-full px-2 py-0.5 ${STATUS_COLOR[j.status] || ""}`}>{j.status}{j.undone ? " · undone" : ""}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && (
          <p className="text-center text-slate-500 text-sm py-12" data-testid="jobs-empty-state">
            No rename jobs yet. Send <span className="mono text-rose-400">/prefix</span> then <span className="mono text-rose-400">/rename email password</span> to the bot.
          </p>
        )}
      </div>
    </section>
  );
}
