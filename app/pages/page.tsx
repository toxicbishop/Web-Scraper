"use client";
import { useCallback, useEffect, useState } from "react";
import { getErrorMessage, deletePage, listPages, PageSummary } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import PageRow from "@/components/PageRow";
import Link from "next/link";

const PAGE_SIZE = 20;

export default function PagesPage() {
  const { token } = useAuthStore();
  const [pages, setPages] = useState<PageSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [skip, setSkip] = useState(0);
  const [queryInput, setQueryInput] = useState("");
  const [domainInput, setDomainInput] = useState("");
  const [q, setQ] = useState("");
  const [domain, setDomain] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await listPages({
        q: q || undefined,
        domain: domain || undefined,
        skip,
        limit: PAGE_SIZE,
      });
      setPages(res.items);
      setTotal(res.total);
    } catch (err) { setError(getErrorMessage(err, "Unable to load pages.")); }
    finally { setLoading(false); }
  }, [q, domain, skip]);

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

  function handleSearch(e: React.FormEvent) {
    e.preventDefault();
    setSkip(0);
    setQ(queryInput.trim());
    setDomain(domainInput.trim());
  }

  function handleClear() {
    setQueryInput("");
    setDomainInput("");
    setSkip(0);
    setQ("");
    setDomain("");
  }

  async function handleDelete(id: number) {
    try {
      await deletePage(id);
      await load();
    } catch (err) {
      setError(getErrorMessage(err, "Unable to delete page."));
    }
  }

  if (!token) {
    return (
      <div className="p-8 max-w-3xl">
        <h1 className="mono text-lg mb-6" style={{ color: "var(--text-primary)" }}>pages</h1>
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
          <h1 className="mono text-lg" style={{ color: "var(--text-primary)" }}>pages</h1>
          <p className="text-sm mt-1" style={{ color: "var(--text-secondary)" }}>
            {total} scraped {total === 1 ? "page" : "pages"} stored.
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

      <form onSubmit={handleSearch} className="grid grid-cols-1 sm:grid-cols-[1fr_180px_auto] gap-2 mb-5">
        <input
          type="text"
          value={queryInput}
          onChange={(e) => setQueryInput(e.target.value)}
          placeholder="search title, url, or content…"
          className="mono rounded-md px-3 py-2 text-xs focus:outline-none"
          style={{ background: "var(--panel)", border: "1px solid var(--border-strong)", color: "var(--text-primary)" }}
        />
        <input
          type="text"
          value={domainInput}
          onChange={(e) => setDomainInput(e.target.value)}
          placeholder="domain (e.g. example.com)"
          className="mono rounded-md px-3 py-2 text-xs focus:outline-none"
          style={{ background: "var(--panel)", border: "1px solid var(--border-strong)", color: "var(--text-primary)" }}
        />
        <div className="flex gap-2">
          <button
            type="submit"
            disabled={loading}
            className="mono text-[11px] px-3 py-2 rounded-md disabled:opacity-40"
            style={{ background: "var(--accent)", color: "#1a1305" }}
          >
            filter
          </button>
          {(q || domain) && (
            <button
              type="button"
              onClick={handleClear}
              className="mono text-[11px] px-3 py-2 rounded-md"
              style={{ border: "1px solid var(--border-strong)", color: "var(--text-secondary)" }}
            >
              clear
            </button>
          )}
        </div>
      </form>

      {error && <p role="alert" className="mono text-xs mb-4" style={{ color: "var(--danger)" }}>{error}</p>}

      {!error && !loading && pages.length === 0 && (
        <div className="border rounded-md p-6 text-center text-sm" style={{ borderColor: "var(--border)", background: "var(--panel)", color: "var(--text-secondary)" }}>
          {q || domain ? "No pages match your filter." : "No pages scraped yet."}
        </div>
      )}

      <div className="flex flex-col gap-2">
        {pages.map((p) => <PageRow key={p.id} {...p} onDelete={handleDelete} />)}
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
