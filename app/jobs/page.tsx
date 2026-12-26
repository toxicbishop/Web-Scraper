"use client";
import { useCallback, useEffect, useState } from "react";
import { getErrorMessage, JobItem, listJobs } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import StatusBadge from "@/components/StatusBadge";
import Link from "next/link";

const STATUS_FILTERS = ["all", "queued", "running", "retrying", "done", "skipped", "failed"] as const;
const PAGE_SIZE = 20;

export default function JobsPage() {
  const { token } = useAuthStore();
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [total, setTotal] = useState(0);
  const [skip, setSkip] = useState(0);
  const [statusFilter, setStatusFilter] = useState<(typeof STATUS_FILTERS)[number]>("all");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await listJobs({
        status: statusFilter === "all" ? undefined : statusFilter,
        skip,
        limit: PAGE_SIZE,
      });
      setJobs(res.items);
      setTotal(res.total);
    } catch (err) { setError(getErrorMessage(err, "Unable to load jobs.")); }
    finally { setLoading(false); }
  }, [statusFilter, skip]);

  useEffect(() => {
    if (!token) return;
    let active = true;
    void Promise.resolve().then(async () => {
      if (!active) return;
      await load();
    });
    return () => {
      active = false;
    };
  }, [token, load]);

  const hasActive = jobs.some((j) => j.status === "queued" || j.status === "running" || j.status === "retrying");

  useEffect(() => {
    if (!token || !hasActive) return;
    const timer = setInterval(() => {
      void load();
    }, 3000);
    return () => clearInterval(timer);
  }, [token, hasActive, load]);

  if (!token) {
    return (
      <div className="p-8 max-w-3xl">
        <h1 className="mono text-lg mb-6" style={{ color: "var(--text-primary)" }}>jobs</h1>
        <div className="border rounded-md p-6 text-center text-sm" style={{ borderColor: "var(--border)", background: "var(--panel)", color: "var(--text-secondary)" }}>
          Sign in from <Link href="/auth" className="mono" style={{ color: "var(--info)" }}>/auth</Link> first.
        </div>
      </div>
    );
  }

  return (
    <div className="p-8 max-w-3xl">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="mono text-lg" style={{ color: "var(--text-primary)" }}>jobs</h1>
          <p className="text-sm mt-1" style={{ color: "var(--text-secondary)" }}>
            Crawl queue and execution history ({total} total{hasActive ? " · auto-refreshing" : ""}).
          </p>
        </div>
        <button
          onClick={load}
          disabled={loading}
          className="mono text-[11px] px-3 py-1.5 rounded-md disabled:opacity-40"
          style={{ border: "1px solid var(--border-strong)", color: "var(--text-secondary)" }}
        >
          {loading ? "loading…" : "refresh →"}
        </button>
      </div>

      <div className="flex gap-2 mb-5 flex-wrap">
        {STATUS_FILTERS.map((s) => (
          <button
            key={s}
            onClick={() => { setStatusFilter(s); setSkip(0); }}
            className="mono text-[12px] px-3 py-1 rounded-md transition-colors"
            style={{
              border: `1px solid ${statusFilter === s ? "var(--accent)" : "var(--border-strong)"}`,
              color: statusFilter === s ? "var(--accent)" : "var(--text-secondary)",
              background: statusFilter === s ? "var(--accent-dim)" : "transparent",
            }}
          >
            {s}
          </button>
        ))}
      </div>

      {error && <p role="alert" className="mono text-xs mb-4" style={{ color: "var(--danger)" }}>{error}</p>}

      {!error && !loading && jobs.length === 0 && (
        <div className="border rounded-md p-6 text-center text-sm" style={{ borderColor: "var(--border)", background: "var(--panel)", color: "var(--text-secondary)" }}>
          No jobs found. Queue one from <Link href="/scrape" className="mono" style={{ color: "var(--info)" }}>/scrape</Link>.
        </div>
      )}

      <div className="flex flex-col gap-2">
        {jobs.map((j) => (
          <div key={j.job_id} className="border rounded-md px-4 py-3" style={{ borderColor: "var(--border)", background: "var(--panel)" }}>
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2 min-w-0">
                <span className="mono text-[12px]" style={{ color: "var(--text-primary)" }}>#{j.job_id}</span>
                <span className="mono text-[11px]" style={{ color: "var(--text-muted)" }}>[{j.mode}]</span>
                <span className="text-sm truncate" style={{ color: "var(--text-secondary)" }}>{j.url}</span>
              </div>
              <StatusBadge status={j.status} />
            </div>
            <p className="mono text-[11px] mt-1" style={{ color: "var(--text-muted)" }}>
              created {new Date(j.created_at).toLocaleString()}
              {j.finished_at && ` · finished ${new Date(j.finished_at).toLocaleString()}`}
            </p>
            {j.error && (
              <p className="mono text-[11px] mt-1.5 break-words" style={{ color: "var(--danger)" }}>
                {j.error}
              </p>
            )}
          </div>
        ))}
      </div>

      {total > PAGE_SIZE && (
        <div className="flex items-center justify-between mt-5">
          <button
            onClick={() => setSkip(Math.max(0, skip - PAGE_SIZE))}
            disabled={skip === 0 || loading}
            className="mono text-[11px] px-3 py-1.5 rounded-md disabled:opacity-40"
            style={{ border: "1px solid var(--border-strong)", color: "var(--text-secondary)" }}
          >
            ← prev
          </button>
          <span className="mono text-[11px]" style={{ color: "var(--text-muted)" }}>
            {skip + 1}–{Math.min(skip + PAGE_SIZE, total)} of {total}
          </span>
          <button
            onClick={() => setSkip(skip + PAGE_SIZE)}
            disabled={skip + PAGE_SIZE >= total || loading}
            className="mono text-[11px] px-3 py-1.5 rounded-md disabled:opacity-40"
            style={{ border: "1px solid var(--border-strong)", color: "var(--text-secondary)" }}
          >
            next →
          </button>
        </div>
      )}
    </div>
  );
}
