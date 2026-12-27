"use client";
import { useState } from "react";
import Link from "next/link";
import { createSchedule, deleteSchedule, getErrorMessage, listSchedules, ScrapeMode, toggleSchedule } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { useResource } from "@/lib/useResource";
import { dateTime, Header, Icon, Notice, Empty, SignedOut } from "@/components/Console";
import StatusBadge from "@/components/StatusBadge";
import Options, { readOptions, selectorError } from "@/components/ScrapeOptions";

export default function SchedulesPage() {
  const { token } = useAuthStore();
  const { value, refresh, error } = useResource(listSchedules, !!token, 15000);
  const [mode, setMode] = useState<ScrapeMode>("static");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);

  async function change(action: () => Promise<unknown>) {
    setBusy(true);
    setProblem("");
    try {
      await action();
      refresh();
    } catch (err) { setProblem(getErrorMessage(err, "Could not update schedules.")); }
    finally { setBusy(false); }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const text = (name: string) => String(data.get(name) || "").trim();
    let options;
    try { options = readOptions(data, mode); }
    catch { setProblem(selectorError); return; }
    void change(async () => {
      await createSchedule(text("url"), {
        ...options, minute: text("minute"), hour: text("hour"), day_of_week: text("week"),
        day_of_month: text("day"), month_of_year: text("month"),
      });
      form.reset();
      setRevision(n => n + 1);
      setMode("static");
    });
  }

  return <>
    <Header title="Schedules" description="Set up recurring jobs. All schedule times use UTC.">
      {token && <Link className="btn" href="/exports"><Icon name="exports" />Exports</Link>}
    </Header>
    {!token ? <SignedOut /> : <>
      <Notice error={problem || error} retry={error ? refresh : undefined} />
      <div className="split">
        <form className="panel padded stack" onSubmit={submit}>
          <h2>Create schedule</h2>
          <label>Target URL<input type="url" name="url" required placeholder="https://example.com" /></label>
          <label>Scrape mode<select value={mode} onChange={e => setMode(e.target.value as ScrapeMode)}>
            <option value="static">Static</option><option value="playwright">Browser</option>
            <option value="crawl">Crawl</option><option value="pagination">Pagination</option>
            <option value="scroll">Scroll</option><option value="click_through">Click through</option>
          </select></label>
          <Options key={revision} mode={mode} />
          <fieldset>
            <legend>Cron expression</legend>
            <div className="cron">
              {[["minute", "Minute"], ["hour", "Hour"], ["day", "Day"], ["month", "Month"], ["week", "Weekday"]].map(([name, label]) =>
                <label key={name}>{label}<input name={name} className="mono" required defaultValue={name === "minute" ? "*/15" : "*"} /></label>
              )}
            </div>
            <p className="hint">The default runs every 15 minutes. Use 0 for Sunday.</p>
          </fieldset>
          <button className="btn primary" disabled={busy}><Icon name="plus" />Create schedule</button>
        </form>
        <section className="panel">
          <div className="panel-head bar">
            <h2>Recurring jobs ({value?.length ?? "…"})</h2>
            <button className="icon-btn" aria-label="Refresh schedules" onClick={refresh}><Icon name="refresh" /></button>
          </div>
          {!value?.length && !error && <Empty>{value ? "No schedules yet." : "Loading schedules…"}</Empty>}
          {value?.map(item => <article key={item.id} className="schedule-row">
            <strong>{item.url}</strong>
            <p className="mono">{item.mode} · {item.cron}</p>
            {(item.mode === "crawl" || item.mode === "pagination") &&
              <p>Page limit {item.max_pages}{item.mode === "crawl" ? " · Depth " + item.max_depth : " · " + (item.next_selector || "Auto-detect")}</p>}
            {item.notify_on && item.notify_on !== "off" &&
              <p>Webhook · {item.notify_on === "changes" ? "Content changes" : "Every run"}</p>}
            <small>{item.last_triggered_at ? "Last run " + dateTime(item.last_triggered_at) : "No runs yet"}</small>
            <div className="bar">
              <StatusBadge status={item.enabled ? "enabled" : "paused"} />
              <div className="inline">
                <button className="btn" disabled={busy} onClick={() => change(() => toggleSchedule(item.id, !item.enabled))}>
                  {item.enabled ? "Pause" : "Resume"}
                </button>
                <button className="icon-btn danger" disabled={busy} aria-label="Delete schedule" onClick={() => {
                  if (window.confirm("Delete this schedule?")) void change(() => deleteSchedule(item.id));
                }}><Icon name="trash" /></button>
              </div>
            </div>
          </article>)}
        </section>
      </div>
    </>}
  </>;
}
