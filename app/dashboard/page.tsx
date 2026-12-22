"use client";
import { useEffect, useState } from "react";
import { getStats, health, listPages, PageSummary, StatsSummary } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import PageRow from "@/components/PageRow";
import PipelineTrace from "@/components/PipelineTrace";
import Link from "next/link";

export default function Dashboard() {
  const { token } = useAuthStore();
  const [online, setOnline] = useState(false);
  const [pages, setPages] = useState<PageSummary[]>([]);
  const [stats, setStats] = useState<StatsSummary | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    health()
      .then(() => {
        if (active) setOnline(true);
      })
      .catch(() => {
        if (active) setOnline(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!token) return;
    let active = true;

    async function fetchRecentPages() {
      await Promise.resolve();
      if (!active) return;
      setLoading(true);
      try {
        const [data, statsData] = await Promise.all([
          listPages({ skip: 0, limit: 5 }),
          getStats(),
        ]);
        if (active) {
          setPages(data.items);
          setStats(statsData);
        }
      } catch {
        // ignore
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
      <div className="flex items-center justify-between mb-8">
        <div>
          <h1 className="mono text-lg" style={{ color: "var(--text-primary)" }}>dashboard</h1>
          <p className="text-sm mt-1" style={{ color: "var(--text-secondary)" }}>
            Pipeline status and recent crawl results.
          </p>
        </div>
        <PipelineTrace online={online} />
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-8">
        {[
          { label: "pages scraped", value: token ? String(stats?.total_pages ?? visiblePages.length) : "—" },
          {
            label: "jobs",
            value: token && stats ? `${stats.total_jobs} (${stats.jobs_by_status.queued + stats.jobs_by_status.running} active)` : "—",
          },
          {
            label: "schedules",
            value: token && stats ? `${stats.active_schedules}/${stats.total_schedules}` : "—",
          },
          { label: "api", value: online ? "online" : "offline", color: online ? "var(--success)" : "var(--danger)" },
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

      {token && !isLoading && visiblePages.length === 0 && (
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
