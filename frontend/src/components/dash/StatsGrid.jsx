import { FileCheck, FolderSync, Users, Zap } from "lucide-react";

const fmt = (n) => (n ?? 0).toLocaleString();

export default function StatsGrid({ stats }) {
  const cards = [
    { id: "active-users", title: "Authorized users", value: fmt(stats?.authorized), sub: `${fmt(stats?.users)} seen total`, Icon: Users, accent: "#06B6D4" },
    { id: "total-renamed", title: "Files renamed", value: fmt(stats?.renamed), sub: `${fmt(stats?.failed)} failed`, Icon: FileCheck, accent: "#E11D48" },
    { id: "total-jobs", title: "Rename jobs", value: fmt(stats?.jobs), sub: "all time", Icon: FolderSync, accent: "#F59E0B" },
    { id: "avg-speed", title: "Avg speed", value: `${stats?.avg_speed ?? 0}`, unit: "files/s", sub: `peak ${stats?.max_speed ?? 0} f/s`, Icon: Zap, accent: "#10B981" },
  ];
  return (
    <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
      {cards.map(({ id, title, value, unit, sub, Icon, accent }, i) => (
        <div key={id} className="panel rise p-5 relative overflow-hidden" style={{ animationDelay: `${i * 70}ms` }} data-testid={`stat-card-${id}`}>
          <div className="absolute -right-6 -top-6 h-24 w-24 rounded-full opacity-10" style={{ background: accent }} />
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">{title}</span>
            <Icon size={16} style={{ color: accent }} />
          </div>
          <div className="mt-4 flex items-baseline gap-2">
            <span className="text-3xl font-black tracking-tight mono" data-testid={`stat-value-${id}`}>{value}</span>
            {unit && <span className="text-xs text-slate-500">{unit}</span>}
          </div>
          <p className="mt-1 text-xs text-slate-500">{sub}</p>
        </div>
      ))}
    </section>
  );
}
