"use client";
import { Suspense, useCallback, useState } from "react";
import { useSearchParams } from "next/navigation";
import { isActive, listJobs, JobItem } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { useResource } from "@/lib/useResource";
import { dateTime, Empty, Header, Icon, NewScrape, Notice, Pager, SignedOut } from "@/components/Console";
import JobMonitor, { Progress } from "@/components/JobMonitor";
import StatusBadge from "@/components/StatusBadge";

const states = ["all", "queued", "running", "retrying", "done", "failed", "skipped", "cancelled"];

export default function JobsPage() {
  return <Suspense fallback={<Empty>Loading jobs…</Empty>}><JobList /></Suspense>;
}

function JobList() {
  const query = useSearchParams();
  const { token } = useAuthStore();
  const [status, setStatus] = useState("all");
  const [skip, setSkip] = useState(0);
  const [expanded, setExpanded] = useState<number | null>(() => Number(query.get("job")) || null);
  const load = useCallback(() => listJobs({
    status: status === "all" ? undefined : status, limit: 20, skip,
  }), [status, skip]);
  const { value, error, refresh } = useResource(load, !!token, 3000);

  function onRetry(job: JobItem) {
    setStatus("all");
    setSkip(0);
    setExpanded(job.job_id);
  }

  return <>
    <Header title="Jobs" description="Track scrapes, inspect results and retry previous runs.">
      {token && <NewScrape />}
    </Header>
    {!token ? <SignedOut /> : <>
      <div className="bar filters">
        <select aria-label="Filter jobs by status" value={status} onChange={e => {
          setStatus(e.target.value); setExpanded(null); setSkip(0);
        }}>
          {states.map(state => <option key={state} value={state}>{state === "all" ? "All statuses" : state}</option>)}
        </select>
        <div className="inline"><small>{value?.total ?? "…"} {value?.total === 1 ? "job" : "jobs"} · Auto-refresh</small>
          <button className="icon-btn" onClick={refresh} aria-label="Refresh jobs"><Icon name="refresh" /></button>
        </div>
      </div>
      <Notice error={error} retry={refresh} />
      <div className="panel">
        {!value && !error && <Empty>Loading jobs…</Empty>}
        {value && !value.items.length && <Empty>No jobs match this view.</Empty>}
        {value?.items.map(job => (
          <article className="job-row" key={job.job_id}>
            <button className="job-summary" aria-expanded={expanded === job.job_id}
              onClick={() => setExpanded(expanded === job.job_id ? null : job.job_id)}>
              <span className="mono id">#{job.job_id}</span>
              <span className="grow">
                <strong className="truncate">{job.url}</strong>
                <span className="metadata">{job.mode.replace("_", " ")} · {dateTime(job.created_at)}</span>
                {isActive(job) && <Progress job={job} />}
              </span>
              <StatusBadge status={job.status} /><Icon name="chevron" />
            </button>
            {expanded === job.job_id && <JobMonitor id={job.job_id} onRetry={onRetry} onChange={refresh} />}
          </article>
        ))}
      </div>
      <Pager skip={skip} total={value?.total ?? 0} onChange={setSkip} />
    </>}
  </>;
}
