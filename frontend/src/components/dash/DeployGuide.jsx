import { useState } from "react";

const TABS = {
  docker: ["cp backend/env.example backend/.env", "# set TELEGRAM_BOT_TOKEN", "docker compose up -d --build"],
  python: [
    "cd backend",
    "pip install -r requirements-bot.txt",
    "cp env.example .env",
    "python -m megabot",
  ],
  env: [
    "TELEGRAM_BOT_TOKEN=<from @BotFather>",
    "OWNER_ID=<your Telegram user id>",
    "MONGO_URL=mongodb://localhost:27017",
    "DB_NAME=megabot",
    "SESSION_SECRET=<Fernet key>",
    "RUN_BOT=true   # false if bot runs elsewhere",
  ],
  botfather: ["1. Open t.me/BotFather → /newbot", "2. Pick a name + username", "3. Copy token into TELEGRAM_BOT_TOKEN", "4. Send /login email password in the private bot chat", "5. Set /prefix, then send /rename", "6. Use /manager to manage accounts as the owner"],
};

export default function DeployGuide() {
  const [tab, setTab] = useState("docker");
  return (
    <section className="panel p-5" data-testid="deploy-guide-panel">
      <h2 className="text-lg font-bold tracking-tight mb-4">Setup &amp; deploy</h2>
      <div className="flex gap-1 mb-4 border-b border-slate-800">
        {Object.keys(TABS).map((t) => (
          <button key={t} onClick={() => setTab(t)} data-testid={`deploy-guide-tab-${t}`}
            className={`px-3 py-2 text-sm capitalize -mb-px border-b-2 transition-colors ${tab === t ? "border-rose-500 text-white" : "border-transparent text-slate-500 hover:text-slate-300"}`}>{t}</button>
        ))}
      </div>
      <pre className="bg-[#030712] border border-slate-800 rounded-xl mono text-xs p-4 text-sky-300 overflow-x-auto scroll-thin" data-testid="deploy-guide-content">
        {TABS[tab].map((l) => (l.startsWith("#") || /^\d\./.test(l) ? l : `$ ${l}`)).join("\n")}
      </pre>
      <p className="text-xs text-slate-500 mt-3">The bot saves encrypted MEGA sessions. It does not store passwords. Use /manager in the owner's private chat for account and file management.</p>
    </section>
  );
}
