import { useState } from "react";
import { Check, Copy } from "lucide-react";

export default function CommandsPanel({ commands }) {
  const [copied, setCopied] = useState(null);
  const copy = async (c) => {
    try { await navigator.clipboard.writeText(`/${c}`); } catch (e) { console.error(e); }
    setCopied(c);
    setTimeout(() => setCopied(null), 1200);
  };
  return (
    <section className="panel p-5" data-testid="bot-commands-panel">
      <h2 className="text-lg font-bold tracking-tight mb-1">Bot commands</h2>
      <p className="text-xs text-slate-500 mb-4">Set a prefix once, then /rename renames everything in your MEGA.</p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-[360px] overflow-y-auto scroll-thin pr-1">
        {commands.filter((c) => c.command !== "help").map(({ command, description }) => (
          <button key={command} onClick={() => copy(command)} data-testid={`copy-command-btn-${command}`}
            className="group flex items-center justify-between text-left rounded-lg border border-slate-800 px-3 py-2 hover:border-rose-600/60 hover:bg-slate-800/40 transition-colors">
            <span>
              <span className="mono text-sm text-rose-400">/{command}</span>
              <span className="block text-[11px] text-slate-500">{description}</span>
            </span>
            {copied === command ? <Check size={14} className="text-emerald-400" /> : <Copy size={13} className="text-slate-600 group-hover:text-slate-300" />}
          </button>
        ))}
      </div>
    </section>
  );
}
