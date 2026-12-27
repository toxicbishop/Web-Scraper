"use client";
import { useState } from "react";
import { createAccount, getAccounts, getErrorMessage, getWorkers, setAccess, type Account } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { useResource } from "@/lib/useResource";
import { useAccount } from "@/components/Workspace";
import { dateTime, Empty, Header, Icon, Notice, SignedOut } from "@/components/Console";

function Workers() {
  const { value, refresh, error } = useResource(getWorkers, true, 30000);
  const limits = value?.limits;
  return <section className="panel">
    <div className="bar panel-head">
      <h2 className="inline"><Icon name="pulse" />Workers</h2>
      <div className="inline"><small>Updates every 30 seconds</small>
        <button className="icon-btn" onClick={refresh} aria-label="Refresh workers"><Icon name="refresh" /></button>
      </div>
    </div>
    <Notice error={error} retry={refresh} />
    {!value && !error && <Empty>Checking workers…</Empty>}
    {value?.status === "inline" && <Empty>Inline mode runs scrapes in the API. Start Celery workers to apply process limits.</Empty>}
    {value?.status === "unavailable" && <Empty>No workers responded. Check the broker and Celery processes.</Empty>}
    {value?.workers.map(worker => <div className="worker-line" key={worker.name}>
      <div><strong className="inline"><span className="dot online" />{worker.name}</strong>
        <small>{worker.uptime == null ? "Uptime unknown" : "Up for " + Math.floor(worker.uptime / 60) + " min"}</small>
      </div>
      <div>
        <div className="bar"><small>Active tasks</small><strong className="mono">{worker.active ?? "–"} / {worker.capacity ?? "–"}</strong></div>
        {worker.capacity && worker.active != null && <progress aria-label="Active worker slots" max={worker.capacity} value={worker.active} />}
      </div>
      <div><small>Tasks received</small><strong className="mono">{worker.received.toLocaleString()}</strong></div>
    </div>)}
    {limits && value?.status !== "inline" && <div className="worker-limits">
      <span>Soft limit <strong>{limits.soft_seconds}s</strong></span>
      <span>Hard limit <strong>{limits.hard_seconds}s</strong></span>
      <span>Recycle after <strong>{limits.tasks_per_child} tasks</strong> or <strong>{Math.round(limits.memory_kib / 1024)} MiB</strong> per process</span>
    </div>}
  </section>;
}

function Accounts() {
  const { value, error, refresh } = useResource(getAccounts, true);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [message, setMessage] = useState("");

  async function change(action: () => Promise<Account>) {
    setProblem("");
    setMessage("");
    setBusy(true);
    try {
      const result = await action();
      setMessage(result.username + (result.enabled ? " has access." : " has been disabled."));
      refresh();
    } catch (err) { setProblem(getErrorMessage(err, "Could not update account.")); }
    finally { setBusy(false); }
  }

  return <div className="split">
    <form className="panel padded stack" method="post" onSubmit={e => {
      e.preventDefault();
      const form = e.currentTarget;
      const data = new FormData(form);
      void change(async () => {
        const account = await createAccount(String(data.get("username")), String(data.get("password")));
        form.reset();
        return account;
      });
    }}>
      <div><h2>New account</h2><p>Each person gets their own jobs, schedules, pages and exports.</p></div>
      <label>Username<input name="username" autoComplete="off" required maxLength={80} pattern="[A-Za-z0-9_][A-Za-z0-9_.\-]*" /></label>
      <div><label>Password<input name="password" type="password" autoComplete="new-password" required minLength={12} maxLength={512} /></label>
        <small>Use at least 12 characters.</small></div>
      <button className="btn primary" disabled={busy}><Icon name="plus" />Create account</button>
      <Notice error={problem} />
      {message && <p className="success-note" role="status">{message}</p>}
    </form>
    <section className="panel">
      <div className="bar panel-head">
        <h2>Member accounts ({value?.length ?? "…"})</h2>
        <button className="icon-btn" onClick={refresh} aria-label="Refresh accounts"><Icon name="refresh" /></button>
      </div>
      <Notice error={error} retry={refresh} />
      {!value?.length && !error && <Empty>{value ? "No members yet." : "Loading accounts…"}</Empty>}
      {value?.map(account => <div key={account.id} className="bar member-row">
        <div><strong>{account.username}</strong><p className="hint">Created {dateTime(account.created_at)}</p></div>
        <div className="inline">
          <span className={"badge " + (account.enabled ? "enabled" : "paused")}>{account.enabled ? "Enabled" : "Disabled"}</span>
          <button className={account.enabled ? "btn danger" : "btn"} disabled={busy}
            onClick={() => change(() => setAccess(account.id, !account.enabled))}>
            {account.enabled ? "Disable" : "Enable"}
          </button>
        </div>
      </div>)}
      {!!value?.length && <p className="member-row hint">Disabling an account ends its sessions and skips future scheduled runs. Saved data stays available when access returns.</p>}
    </section>
  </div>;
}

export default function AdminPage() {
  const token = useAuthStore(s => s.token);
  const { profile, error, refresh } = useAccount();
  return <>
    <Header title="Administration" description="Monitor worker capacity and manage account access." />
    {!token ? <SignedOut /> : error ? <Notice error={error} retry={refresh} /> :
      !profile ? <Empty>Checking access…</Empty> :
      !profile.admin ? <Empty>Administrator access required.</Empty> :
      <div className="stack"><Workers /><Accounts /></div>}
  </>;
}
