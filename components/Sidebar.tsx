"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useRef } from "react";
import { useAuthStore } from "@/lib/store";
import { Icon, type IconName } from "./Console";
import { useAccount } from "./Workspace";

const routes: [string, string, IconName][] = [
  ["/dashboard", "Dashboard", "dashboard"], ["/scrape", "New scrape", "plus"],
  ["/jobs", "Jobs", "jobs"], ["/pages", "Pages", "pages"],
  ["/schedules", "Schedules", "schedules"], ["/exports", "Exports", "exports"],
];

function Brand() {
  return <Link className="brand" href="/dashboard"><span><Icon name="logo" size={21} /></span>Web Scraper</Link>;
}

function Navigation({ close }: { close?: () => void }) {
  const path = usePathname();
  const { profile } = useAccount();
  const { token, clearToken } = useAuthStore();
  return <div className="nav-body">
    <div className="bar" onClick={close}>
      <Brand />
      {close && <button className="icon-btn" aria-label="Close navigation"><Icon name="close" /></button>}
    </div>
    <nav aria-label="Workspace" onClick={close}>
      <div className="eyebrow">Workspace</div>
      {routes.map(([href, label, name]) => (
        <Link key={href} href={href} aria-current={path === href ? "page" : undefined}>
          <Icon name={name} />{label}
        </Link>
      ))}
      {profile?.admin && <Link href="/admin" aria-current={path === "/admin" ? "page" : undefined}>
        <Icon name="pulse" />Administration
      </Link>}
    </nav>
    <div className="account">
      {token ? <>
        <span className="inline"><span className="dot online" /><span className="truncate">{profile?.username ?? "Signed in"}</span></span>
        <button className="icon-btn" aria-label="Sign out" title="Sign out"
          onClick={() => { clearToken(); close?.(); }}><Icon name="out" /></button>
      </> : <Link className="inline" onClick={close} href="/auth"><Icon name="auth" />Sign in</Link>}
    </div>
  </div>;
}

export default function Sidebar() {
  const drawer = useRef<HTMLDialogElement>(null);
  return <>
    <aside className="rail"><Navigation /></aside>
    <div className="mobile-bar">
      <Brand />
      <button className="icon-btn" aria-label="Open navigation" aria-haspopup="dialog"
        onClick={() => drawer.current?.showModal()}><Icon name="menu" size={22} /></button>
    </div>
    <dialog aria-label="Navigation" className="drawer" ref={drawer}
      onClick={e => { if (e.target === drawer.current) drawer.current.close(); }}>
      <Navigation close={() => drawer.current?.close()} />
    </dialog>
  </>;
}
