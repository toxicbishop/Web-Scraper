"use client";
import Link from "next/link";
import { getStats, health, isActive, listJobs, listPages, serviceHealth } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { useResource } from "@/lib/useResource";
import { dateTime, Empty, Header, Icon, IconName, NewScrape, Notice, SignedOut } from "@/components/Console";
import PageRow from "@/components/PageRow";
import StatusBadge from "@/components/StatusBadge";
import PipelineTrace from "@/components/PipelineTrace";

const recentPages = () => listPages({ limit: 5 });
const recentJobs = () => listJobs({ limit: 5 });

export default function Dashboard() {
  const signedIn = !!useAuthStore(state => state.token);
  const api = useResource(health, true, 30000);
  const services = useResource(serviceHealth, signedIn, 30000);
  const pages = useResource(recentPages, signedIn, 15000);
  const jobs = useResource(recentJobs, signedIn, 5000);
  const stats = useResource(getStats, signedIn, 5000);
  const totals = stats.value;
  const counts = totals?.jobs_by_status;
  const cards: { name: string; value?: number; icon: IconName; href: string; note: string }[] = [
    { name: "Saved pages", value: totals?.total_pages, icon: "pages", href: "/pages", note: "In collection" },
    { name: "Total jobs", value: totals?.total_jobs, icon: "jobs", href: "/jobs", note: (counts?.done ?? "—") + " completed" },
    { name: "Active jobs", value: counts && counts.running + counts.queued + counts.retrying, icon: "pulse",
      href: "/jobs", note: (counts?.running ?? "—") + " running" },
    { name: "Schedules", value: totals?.total_schedules, icon: "schedules", href: "/schedules",
      note: (totals?.active_schedules ?? "—") + " enabled" },
  ];
  return <>
    <Header title="Dashboard" description="Monitor your scraping jobs and saved pages.">
      {signedIn && <NewScrape />}
    </Header>
    {!signedIn ? <SignedOut /> : <>
      <Notice error={stats.error || services.error} retry={() => { stats.refresh(); services.refresh(); }} />
      <div className="metrics">
        {cards.map(card => <Link href={card.href} className="panel metric" key={card.name}>
          <span className="bar">{card.name}<Icon name={card.icon} size={19} /></span>
          <strong>{card.value?.toLocaleString() ?? "—"}</strong>
          <small>{card.note}</small>
        </Link>)}
      </div>
      <PipelineTrace api={api.error ? "offline" : api.value?.status === "ok" ? "online" : "unknown"}
        services={services.error ? undefined : services.value} />
      <div className="dashboard-grid">
        <section className="panel">
          <div className="panel-head bar">
            <h2>Recent jobs</h2>
            <Link className="inline link" href="/jobs">All jobs <Icon name="arrow" size={15} /></Link>
          </div>
          <Notice error={jobs.error} retry={jobs.refresh} />
          {jobs.value?.items.map(job => <Link className="recent-job" key={job.job_id} href={"/jobs?job=" + job.job_id}>
            <span className="grow">
              <strong className="truncate">{job.url.replace(/^https?:\/\//, "")}</strong>
              <span className="metadata">#{job.job_id} · {isActive(job) ? job.progress + "%" : dateTime(job.created_at)}</span>
            </span>
            <StatusBadge status={job.status} />
          </Link>)}
          {jobs.value?.total === 0 && <Empty>No jobs yet. <Link href="/scrape" className="link">Start a scrape</Link></Empty>}
        </section>
        <section className="panel">
          <div className="panel-head bar">
            <h2>Recent pages</h2>
            <Link className="inline link" href="/pages">All pages <Icon name="arrow" size={15} /></Link>
          </div>
          <Notice error={pages.error} retry={pages.refresh} />
          {pages.value?.items.map(page => <PageRow key={page.id} {...page} />)}
          {pages.value?.total === 0 && <Empty>Saved results will appear here.</Empty>}
        </section>
      </div>
    </>}
  </>;
}
