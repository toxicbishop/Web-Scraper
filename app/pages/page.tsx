"use client";
import { useCallback, useState } from "react";
import Link from "next/link";
import { deletePage, getErrorMessage, listPages } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { useResource } from "@/lib/useResource";
import { Header, Empty, Icon, Notice, Pager, SignedOut } from "@/components/Console";
import PageRow from "@/components/PageRow";

export default function PagesPage() {
  const { token } = useAuthStore();
  const [skip, setSkip] = useState(0);
  const [filters, setFilters] = useState({ q: "", domain: "" });
  const [changed, setChanged] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const load = useCallback(() => listPages({ ...filters, changed, skip, limit: 20 }), [filters, changed, skip]);
  const { value, error, refresh } = useResource(load, !!token);

  async function remove(id: number) {
    setDeleteError("");
    try {
      await deletePage(id);
      if (value?.items.length === 1 && skip > 0) setSkip(skip - 20);
      else refresh();
    } catch (err) { setDeleteError(getErrorMessage(err, "Unable to delete page.")); }
  }

  return <>
    <Header title="Pages" description="Search saved content and inspect extracted fields.">
      {token && <Link href="/exports" className="btn"><Icon name="exports" />Export data</Link>}
    </Header>
    {!token ? <SignedOut /> : <>
      <form className="filters search" onSubmit={event => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        setFilters({ q: String(data.get("q")).trim(), domain: String(data.get("domain")).trim() });
        setSkip(0);
      }} onReset={() => { setFilters({ q: "", domain: "" }); setSkip(0); }}>
        <input name="q" aria-label="Search pages" placeholder="Search title, URL or text" />
        <input name="domain" aria-label="Domain" placeholder="Domain" title="Matches this host and its subdomains" />
        <button className="btn primary"><Icon name="search" size={16} />Search</button>
        {(filters.q || filters.domain) && <button type="reset" className="btn">Clear</button>}
      </form>
      <Notice error={error || deleteError} retry={error ? refresh : undefined} />
      <section className="panel">
        <div className="panel-head bar">
          <h2>{value?.total ?? "…"} saved {value?.total === 1 ? "page" : "pages"}</h2>
          <label className="inline"><input type="checkbox" checked={changed} onChange={e => {
            setChanged(e.target.checked); setSkip(0);
          }} />Changed pages only</label>
          <button className="icon-btn" onClick={refresh} aria-label="Refresh pages"><Icon name="refresh" /></button>
        </div>
        {value && !value.items.length && <Empty>No saved pages match this view.</Empty>}
        {value?.items.map(page => <PageRow key={page.id + "-" + page.version_count} {...page} onDelete={remove} />)}
      </section>
      <Pager skip={skip} total={value?.total ?? 0} onChange={setSkip} />
    </>}
  </>;
}
