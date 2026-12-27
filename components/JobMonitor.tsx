"use client";
import { useCallback, useState } from "react";
import { cancelJob, getErrorMessage, getJobStatus, isActive, JobItem, retryJob } from "@/lib/api";
import { useResource } from "@/lib/useResource";
import { dateTime, Icon, Notice } from "./Console";
import PageRow from "./PageRow";
import StatusBadge from "./StatusBadge";

const followJob = (job: JobItem) => isActive(job) || job.webhook_status === "pending";
const delivery = {
  pending: "Sending webhook…",
  delivered: "Webhook delivered.",
  failed: "Webhook delivery failed. Check the receiving service and server configuration.",
  unchanged: "No content changes. No webhook sent.",
  unknown: "Webhook delivery could not be confirmed.",
};

export function Progress({ job }: { job: JobItem }) {
  return <span className="progress">
    <progress value={job.progress} max={100} aria-label={"Progress of job " + job.job_id} />
    <span className="mono">{job.progress}%</span>
  </span>;
}

export default function JobMonitor({ id, onRetry, onChange }: {
  id: number; onRetry: (job: JobItem) => void; onChange?: () => void;
}) {
  const load = useCallback(() => getJobStatus(id), [id]);
  const { value: job, error, refresh } = useResource(load, true, 1500, followJob);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");

  async function act(cancel: boolean) {
    setBusy(true);
    setActionError("");
    try {
      if (cancel) {
        await cancelJob(id);
        refresh();
      } else {
        onRetry(await retryJob(id));
      }
      onChange?.();
    } catch (err) {
      setActionError(getErrorMessage(err, cancel ? "Cancellation failed." : "Could not restart job."));
      refresh();
    } finally {
      setBusy(false);
    }
  }

  return <section className="monitor" aria-label={"Job #" + id}>
    <Notice error={error || actionError} retry={error ? refresh : undefined} />
    {!job && !error && <p role="status">Loading job #{id}…</p>}
    {job && <>
      <div className="bar">
        <div className="inline">
          <h2>Job #{job.job_id}</h2>
          <span role="status"><StatusBadge status={job.status} /></span>
          {job.retry_of && <small>Retry of #{job.retry_of}</small>}
        </div>
        {isActive(job) ? (
          <button className="btn danger" onClick={() => act(true)} disabled={busy}>
            <Icon name="close" />Cancel job
          </button>
        ) : job.can_retry && (
          <button className="btn" onClick={() => act(false)} disabled={busy}>
            <Icon name="refresh" />{job.status === "done" ? "Run again" : "Retry job"}
          </button>
        )}
      </div>
      <p className="url">{job.url}</p>
      <Progress job={job} />
      {!isActive(job) && job.webhook_status &&
        <p role="status" className={job.webhook_status === "failed" ? "issue" : ""}>{delivery[job.webhook_status]}</p>}
      {job.error && <p className="issue">{job.error}</p>}
      {job.status === "cancelled" && <p>Work stops at the next checkpoint. Previously saved pages are kept.</p>}
      {job.results.length > 0 && <div className="preview-block">
        <h3>Result preview</h3>
        {job.results.map(page => <PageRow key={page.id} {...page} />)}
        {job.results.length === 20 && <small>Showing up to 20 results. See Pages for the full collection.</small>}
      </div>}
      {job.status === "done" && !job.results.length && <p>No matching saved version is available for this job.</p>}
      <details open className="logs">
        <summary>Execution log <span className="mono">{job.events.length}</span></summary>
        <ol>
          {job.events.length === 0 && <li>No recorded steps for this job.</li>}
          {job.events.slice().reverse().map((event, i) => (
            <li key={i}><time className="mono">{dateTime(event.created_at)}</time>
              <span>{event.message}</span></li>
          ))}
        </ol>
      </details>
    </>}
  </section>;
}
