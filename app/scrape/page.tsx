"use client";
import Link from "next/link";
import { useState } from "react";
import { getErrorMessage, JobItem, triggerScrape, ScrapeMode } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { Empty, Header, Icon, IconName, Notice, SignedOut } from "@/components/Console";
import JobMonitor from "@/components/JobMonitor";

const modes: [ScrapeMode, string, string, IconName][] = [
  ["static", "Static", "Plain HTML pages", "globe"],
  ["playwright", "Browser", "JavaScript with Playwright", "code"],
  ["scroll", "Scroll", "Infinite feeds", "scroll"],
  ["click_through", "Click through", "Open items in a list", "click"],
];

export default function ScrapePage() {
  const { token } = useAuthStore();
  const [mode, setMode] = useState<ScrapeMode>("static");
  const [job, setJob] = useState<JobItem | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function start(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) || "").trim();
    let selectors: Record<string, string> | undefined;
    if (text("selectors")) {
      try {
        selectors = JSON.parse(text("selectors"));
        if (!selectors || typeof selectors !== "object" || Array.isArray(selectors) ||
            Object.entries(selectors).some(([key, value]) => !key.trim() || typeof value !== "string" || !value.trim())) {
          throw new Error();
        }
      } catch {
        setError('Use a JSON object of CSS selectors, such as {"heading":"h1"}.');
        return;
      }
    }
    setError("");
    setBusy(true);
    try {
      const submitted = await triggerScrape(text("url"), {
        mode, selectors,
        ...(mode === "scroll" && { feed_selector: text("feed"), max_scrolls: Number(text("scrolls")) }),
        ...(mode === "click_through" && { item_selector: text("item"), detail_wait_selector: text("detail"),
          max_items: Number(text("items")) }),
      });
      setJob(submitted);
      if (window.matchMedia("(max-width: 1000px)").matches) {
        requestAnimationFrame(() => document.getElementById("run")?.scrollIntoView({ block: "start" }));
      }
    } catch (err) { setError(getErrorMessage(err, "Unable to start scrape.")); }
    finally { setBusy(false); }
  }

  return <>
    <Header title="New scrape" description="Choose a page and how to extract its content." />
    {!token ? <SignedOut /> : <div className="split">
      <form className="panel padded stack" onSubmit={start}>
        <label>Target URL<input name="url" type="url" required placeholder="https://example.com" /></label>
        <fieldset>
          <legend>Scrape mode</legend>
          <div className="choices">
            {modes.map(([value, title, hint, icon]) => <label className="choice" key={value}>
              <input type="radio" name="mode" value={value} checked={mode === value} onChange={() => setMode(value)} />
              <Icon name={icon} /><strong>{title}</strong><small>{hint}</small>
            </label>)}
          </div>
        </fieldset>
        {mode === "scroll" && <div className="pair">
          <label>Feed selector<input name="feed" required defaultValue="body" /></label>
          <label>Max scrolls<input name="scrolls" type="number" required min={1} defaultValue={10} /></label>
        </div>}
        {mode === "click_through" && <>
          <label>Item selector<input name="item" placeholder="a.product" required /></label>
          <div className="pair">
            <label>Wait for selector<input name="detail" required defaultValue="h1" /></label>
            <label>Max items<input name="items" type="number" required min={1} defaultValue={10} /></label>
          </div>
        </>}
        <label>CSS selectors <small>Optional JSON</small>
          <textarea name="selectors" rows={3} className="mono" placeholder={'{"heading":"h1","price":".price"}'} />
        </label>
        <Notice error={error} />
        <button className="btn primary" disabled={busy}>{busy ? "Starting…" : "Start scrape"}<Icon name="arrow" /></button>
      </form>
      <section className="panel" id="run">
        <div className="bar panel-head"><h2>Live activity</h2><Link className="link inline" href="/jobs">All jobs<Icon name="arrow" size={15} /></Link></div>
        {job ? <JobMonitor key={job.job_id} id={job.job_id} onRetry={setJob} /> :
          <Empty><span className="tile"><Icon name="pulse" size={23} /></span>
            <strong>Waiting for a scrape</strong>
            <p>Progress, execution logs and a preview of saved pages will appear here.</p>
          </Empty>}
      </section>
    </div>}
  </>;
}
