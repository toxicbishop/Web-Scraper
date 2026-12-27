"use client";
import { useCallback, useState } from "react";
import { getPage, PageSummary } from "@/lib/api";
import { useResource } from "@/lib/useResource";
import { dateTime, Icon, Notice } from "./Console";
import VersionHistory from "./VersionHistory";

export default function PageRow({ id, title, url, content_preview, scraped_at, has_extracted_data, version_count, changed_at, onDelete }:
  PageSummary & { onDelete?: (id: number) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const load = useCallback(() => getPage(id), [id]);
  const { value, error, refresh } = useResource(load, open);
  const extracted = value?.extracted_data;

  async function remove() {
    if (!onDelete || !window.confirm("Delete this page and its entire version history?")) return;
    setDeleting(true);
    try { await onDelete(id); }
    finally { setDeleting(false); }
  }

  return <article className="page-row">
    <button className="page-summary" aria-expanded={open} onClick={() => setOpen(!open)}>
      <span className="tile"><Icon name="pages" /></span>
      <span className="grow">
        <span className="inline">
          <strong className="truncate">{title || "Untitled page"}</strong>
          {version_count > 1 ? <span className="tag changed">Changed · v{version_count}</span>
            : has_extracted_data && <span className="tag">Structured</span>}
        </span>
        <span className="url truncate">{url}</span>
        {!open && content_preview && <span className="snippet">{content_preview}</span>}
      </span>
      <time>{dateTime(changed_at || scraped_at)}</time>
      <Icon name="chevron" />
    </button>
    {open && <div className="page-detail">
      <Notice error={error} retry={refresh} />
      {!error && !value && <p role="status">Loading content…</p>}
      {value && <>
        {value.version_count > 1 && <VersionHistory key={value.version_count} page={value} />}
        {value.last_seen_at && <small>Last checked {dateTime(value.last_seen_at)}</small>}
        {value.content_truncated && <p className="hint">An earlier scrape truncated this text at 50,000 characters. Scrape the page again to save its full current text.</p>}
        {extracted?.meta_description && <p>{extracted.meta_description}</p>}
        {extracted?.fields && <dl className="fields">
          {Object.entries(extracted.fields).map(([name, text]) => <div key={name}>
            <dt className="mono">{name}</dt><dd>{Array.isArray(text) ? text.join(", ") : text ?? "No match"}</dd>
          </div>)}
        </dl>}
        <p className="content-text" tabIndex={0}>{value.content || "No text extracted."}</p>
        {!!extracted?.links?.length && <details>
          <summary>Links ({extracted.links.length})</summary>
          {extracted.links.map(link => <a className="link block" href={link} key={link} target="_blank" rel="noopener noreferrer">{link}</a>)}
        </details>}
      </>}
      <div className="bar">
        <a className="link inline" href={url} target="_blank" rel="noopener noreferrer">Open source<Icon name="go" size={15} /></a>
        {onDelete && <button className="btn danger" disabled={deleting} onClick={remove}><Icon name="trash" />Delete page</button>}
      </div>
    </div>}
  </article>;
}
