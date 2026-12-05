import { useCallback, useEffect, useState } from "react";
import axios from "axios";
import "@/App.css";
import Header from "@/components/dash/Header";
import StatsGrid from "@/components/dash/StatsGrid";
import JobsTable from "@/components/dash/JobsTable";
import LogFeed from "@/components/dash/LogFeed";
import CommandsPanel from "@/components/dash/CommandsPanel";
import DeployGuide from "@/components/dash/DeployGuide";

const API = `${process.env.REACT_APP_BACKEND_URL}/api`;

export default function App() {
  const [data, setData] = useState({ status: null, stats: null, jobs: [], logs: [], commands: [] });
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [status, stats, jobs, logs, commands] = await Promise.all(
        ["status", "stats", "jobs", "logs", "commands"].map((p) => axios.get(`${API}/${p}`).then((r) => r.data))
      );
      setData({ status, stats, jobs, logs, commands });
    } catch (e) {
      console.error("dashboard load failed", e);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load]);

  return (
    <div className="dash grain" data-testid="dashboard-root">
      <Header status={data.status} onRefresh={load} loading={loading} />
      <main className="relative z-10 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-8">
        <StatsGrid stats={data.stats} />
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div className="lg:col-span-7 xl:col-span-8"><JobsTable jobs={data.jobs} /></div>
          <div className="lg:col-span-5 xl:col-span-4"><LogFeed logs={data.logs} /></div>
        </div>
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div className="lg:col-span-5"><CommandsPanel commands={data.commands} /></div>
          <div className="lg:col-span-7"><DeployGuide /></div>
        </div>
      </main>
    </div>
  );
}
