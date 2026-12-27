import Link from "next/link";
import type { ReactNode } from "react";
import { SESSION_EXPIRED } from "@/lib/api";

const icons = {
  logo: "M12 2 2 7l10 5 10-5-10-5ZM2 12l10 5 10-5M2 17l10 5 10-5",
  dashboard: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  jobs: "M3 6h2M9 6h12M3 12h2M9 12h12M3 18h2M9 18h12",
  pages: "M5 3h10l4 4v14H5zM14 3v5h5M9 12h6M9 16h6",
  exports: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  schedules: "M4 5h16v16H4zM8 3v4m8-4v4M4 10h16M8 15h2m4 0h2",
  auth: "M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2c0-6 16-6 16 0v2",
  menu: "M3 6h18M3 12h18M3 18h18", close: "M6 6l12 12M6 18 18 6",
  plus: "M12 4v16M4 12h16", arrow: "M4 12h16m-7-7 7 7-7 7",
  chevron: "M6 9l6 6 6-6", go: "M6 18 18 6M7 6h11v11",
  refresh: "M20 5v6h-6M4 19v-6h6M5 9a8 8 0 0 1 15 2M4 13a8 8 0 0 0 15 2",
  pulse: "M2 12h5l3-9 4 18 3-9h5", check: "m5 12 4 4L19 6",
  trash: "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
  out: "M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
  globe: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3q-7 9 0 18 7-9 0-18Z",
  code: "m7 7-5 5 5 5m10-10 5 5-5 5M14 3l-4 18",
  click: "M5 4l5 16 3-6 6-3-14-7ZM14 14l6 6",
  scroll: "M6 5h12M6 19h12M12 8v8m-3-3 3 3 3-3",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 6v6l4 2",
};

export type IconName = keyof typeof icons;
export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
    <path d={icons[name]} />
  </svg>;
}

export function Header({ title, description, children }: {
  title: string; description: string; children?: ReactNode;
}) {
  return <header className="page-head">
    <div><h1>{title}</h1><p>{description}</p></div>{children}
  </header>;
}

export function Notice({ error, retry }: { error?: string; retry?: () => void }) {
  return error ? <div role="alert" className="notice">
    {error}
    {error === SESSION_EXPIRED
      ? <Link className="link" href="/auth">Sign in again</Link>
      : retry && <button className="link" onClick={retry}>Try again</button>}
  </div> : null;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function NewScrape() {
  return <Link className="btn primary" href="/scrape"><Icon name="plus" />New scrape</Link>;
}

export function SignedOut() {
  return <div className="panel empty">
    <p>Sign in to access your scraping workspace.</p>
    <Link href="/auth" className="btn primary">Sign in <Icon name="arrow" /></Link>
  </div>;
}

export function dateTime(value: string) {
  const time = /Z$|[+-]\d\d:\d\d$/.test(value) ? value : value + "Z";
  return new Date(time).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

export function Pager({ skip, total, onChange }: { skip: number; total: number; onChange: (n: number) => void }) {
  if (total <= 20 && skip === 0) return null;
  return <div className="bar pager">
    <button className="btn" disabled={!skip} onClick={() => onChange(skip - 20)}>Previous</button>
    <small>{Math.min(skip + 1, total)}–{Math.min(skip + 20, total)} of {total}</small>
    <button className="btn" disabled={skip + 20 >= total} onClick={() => onChange(skip + 20)}>Next</button>
  </div>;
}
