"use client";
import { useEffect, useState } from "react";
import { getErrorMessage, serviceHealth, ServiceHealth, ServiceState, getStats, health, listPages, PageSummary, StatsSummary } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import PageRow from "@/components/PageRow";
import PipelineTrace from "@/components/PipelineTrace";
import Link from "next/link";

export default function Dashboard() {
  const { token } = useAuthStore();
  const [apiStatus, setApiStatus] = useState<ServiceState>("unknown");
  const [services, setServices] = useState<ServiceHealth | null>(null);
  const [error, setError] = useState("");
  const [healthError, setHealthError] = useState("");
  const [pages, setPages] = useState<PageSummary[]>([]);
  const [stats, setStats] = useState<StatsSummary | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    async function check() {
      const [api, deps] = await Promise.allSettled([
        health(),
        token ? serviceHealth() : Promise.resolve(null),
      ]);
      if (!active) return;
      setApiStatus(api.status === "fulfilled" && api.value.status === "ok" ? "online" : "offline");
      setServices(deps.status === "fulfilled" ? deps.value : null);
      setHealthError(deps.status === "rejected" ? getErrorMessage(deps.reason, "Service checks unavailable.") : "");
    }
    void check();
    const timer = setInterval(check, 30000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [token]);

  useEffect(() => {
    if (!token) return;
    let active = true;

    async function fetchRecentPages() {
      await Promise.resolve();
      if (!active) return;
      setLoading(true);
      setError("");
      try {
        const [data, statsData] = await Promise.all([
          listPages({ skip: 0, limit: 5 }),
          getStats(),
        ]);
        if (active) {
          setPages(data.items);
          setStats(statsData);
        }
      } catch (err) {
        if (active) setError(getErrorMessage(err, "Unable to load dashboard data."));
      } finally {
        if (active) setLoading(false);
      }
    }

    void fetchRecentPages();
    return () => {
      active = false;
    };
  }, [token]);

  const visiblePages = token ? pages : [];
  const isLoading = Boolean(token) && loading;

  return (
    <div className="p-8 max-w-4xl">
      <div className="flex flex-wrap items-center justify-between gap-4 mb-8">
        <div>
          <h1 className="mono text-lg" style={{ color: "var(--text-primary)" }}>dashboard</h1>
          <p className="text-sm mt-1" style={{ color: "var(--text-secondary)" }}>
            Pipeline status and recent crawl results.
          </p>
        </div>
        <PipelineTrace api={apiStatus} services={token ? services : null} />
      </div>

      {token && (error || healthError) && (
        <p role="alert" className="mono text-xs mb-4" style={{ color: "var(--danger)" }}>{error || healthError}</p>
      )}

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-8">
        {[
          { label: "pages scraped", value: token && stats ? String(stats.total_pages) : "—" },
          {
            label: "jobs",
            value: token && stats ? `${stats.total_jobs} (${stats.jobs_by_status.queued + stats.jobs_by_status.running + stats.jobs_by_status.retrying} active)` : "—",
          },
          {
            label: "schedules",
            value: token && stats ? `${stats.active_schedules}/${stats.total_schedules}` : "—",
          },
          { label: "api", value: apiStatus, color: apiStatus === "online" ? "var(--success)" : "var(--text-secondary)" },
        ].map((m) => (
          <div key={m.label} className="border rounded-md p-4" style={{ borderColor: "var(--border)", background: "var(--panel)" }}>
            <p className="mono text-[11px] uppercase tracking-wider mb-1.5" style={{ color: "var(--text-muted)" }}>
              {m.label}
            </p>
            <p className="mono text-lg" style={{ color: m.color ?? "var(--text-primary)" }}>
              {m.value}
            </p>
          </div>
        ))}
      </div>

      <div className="flex items-center justify-between mb-3">
        <p className="mono text-[11px] uppercase tracking-wider" style={{ color: "var(--text-muted)" }}>
          recent pages
        </p>
        <Link href="/pages" className="mono text-[11px]" style={{ color: "var(--info)" }}>
          view all →
        </Link>
      </div>

      {!token && (
        <div className="border rounded-md p-6 text-center text-sm" style={{ borderColor: "var(--border)", background: "var(--panel)", color: "var(--text-secondary)" }}>
          Sign in from <Link href="/auth" className="mono" style={{ color: "var(--info)" }}>/auth</Link> to see data.
        </div>
      )}

      {isLoading && (
        <p className="mono text-[13px] p-6 text-center" style={{ color: "var(--text-muted)" }}>loading…</p>
      )}

      {token && !error && !isLoading && visiblePages.length === 0 && (
        <div className="border rounded-md p-6 text-center text-sm" style={{ borderColor: "var(--border)", background: "var(--panel)", color: "var(--text-secondary)" }}>
          No pages scraped yet. Queue one from <Link href="/scrape" className="mono" style={{ color: "var(--info)" }}>/scrape</Link>.
        </div>
      )}

      <div className="flex flex-col gap-2">
        {visiblePages.map((p) => <PageRow key={p.id} {...p} />)}
      </div>
    </div>
  );
}
