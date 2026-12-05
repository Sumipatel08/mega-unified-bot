import { RefreshCw, Send } from "lucide-react";

const since = (iso) => {
  if (!iso) return "—";
  const s = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h}h ${m}m` : `${m}m ${s % 60}s`;
};

export default function Header({ status, onRefresh, loading }) {
  const online = status?.running;
  const color = online ? "text-emerald-400" : status?.token_configured ? "text-red-400" : "text-amber-400";
  const label = online ? "Online" : status?.token_configured ? "Error" : "No token";
  return (
    <header className="sticky top-0 z-40 backdrop-blur-xl bg-[#090D16]/80 border-b border-slate-800/80">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-4 flex flex-wrap items-center gap-4 justify-between">
        <div className="flex items-center gap-3">
          <div className="h-10 w-10 rounded-xl bg-[#E11D48] grid place-items-center font-black text-lg shadow-[0_0_24px_rgba(225,29,72,.35)]" style={{ fontFamily: "Outfit" }}>M</div>
          <div>
            <h1 className="text-xl sm:text-2xl font-extrabold tracking-tight" data-testid="dashboard-title">MEGA Bulk Renamer</h1>
            <p className="text-xs text-slate-400">Telegram bot control room</p>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <div className="panel px-4 py-2 flex items-center gap-3" data-testid="bot-status-badge">
            <span className={`pulse-dot h-2.5 w-2.5 rounded-full bg-current ${color}`} />
            <span className={`text-sm font-semibold ${color}`} data-testid="bot-status-label">{label}</span>
            <span className="text-xs text-slate-500 mono" data-testid="bot-uptime">up {since(status?.started_at)}</span>
          </div>
          {status?.username && (
            <a href={`https://t.me/${status.username}`} target="_blank" rel="noreferrer" data-testid="open-bot-link"
              className="flex items-center gap-2 rounded-full bg-[#E11D48] hover:bg-rose-500 px-4 py-2 text-sm font-semibold transition-colors">
              <Send size={14} /> @{status.username}
            </a>
          )}
          <button onClick={onRefresh} data-testid="refresh-status-button" aria-label="Refresh"
            className="h-9 w-9 grid place-items-center rounded-full border border-slate-700 hover:bg-slate-800 transition-colors">
            <RefreshCw size={15} className={loading ? "animate-spin" : ""} />
          </button>
        </div>
      </div>
      {status && !online && status.error && (
        <div className="bg-amber-500/10 border-t border-amber-500/20 text-amber-300 text-xs px-4 py-2 text-center mono" data-testid="bot-error-banner">
          {status.error}
        </div>
      )}
    </header>
  );
}
