"use client";
import { useCallback, useState } from "react";
import { getVersion, PageDetail } from "@/lib/api";
import { useResource } from "@/lib/useResource";
import { dateTime, Icon, Notice } from "./Console";

// Bound comparison work even for long or highly repetitive pages. Mark the
// changed span between a common prefix and suffix, preserving whitespace.
function Comparison({ before, after }: { before: string; after: string }) {
  const left = before.split(/(\s+)/);
  const right = after.split(/(\s+)/);
  let start = 0;
  let end = 0;
  const limit = Math.min(left.length, right.length);
  while (start < limit && left[start] === right[start]) start++;
  while (end < limit - start && left[left.length - end - 1] === right[right.length - end - 1]) end++;
  if (before === after) return <p className="content-text">{before}</p>;
  return <p className="content-text" tabIndex={0}>
    {left.slice(0, start).join("")}
    {start < left.length - end && <del>{left.slice(start, left.length - end).join("")}</del>}
    {" "}
    {start < right.length - end && <ins>{right.slice(start, right.length - end).join("")}</ins>}
    {right.slice(right.length - end).join("")}
  </p>;
}

function Snapshot({ page, number }: { page: PageDetail; number: number }) {
  const load = useCallback(() => getVersion(page.id, number), [page.id, number]);
  const { value, error, refresh } = useResource(load, true);
  if (error) return <Notice error={error} retry={refresh} />;
  if (!value) return <p role="status">Loading version…</p>;
  const previous = value.extracted_data?.fields || {};
  const current = page.extracted_data?.fields || {};
  const fields = [...new Set([...Object.keys(previous), ...Object.keys(current)])];
  const format = (v: string | string[] | null | undefined) =>
    Array.isArray(v) ? v.join(", ") : v === undefined ? "Absent" : v ?? "No match";

  return <>
    <p className="hint">Comparing v{number} from {dateTime(value.created_at)} with the current v{page.version_count}.</p>
    {(value.content_truncated || page.content_truncated) &&
      <p className="hint">This comparison includes truncated text. Changes beyond 50,000 characters may be missing.</p>}
    <div className="inline change-key"><del>Removed</del><ins>Added</ins></div>
    {value.title !== page.title && <Comparison before={value.title || ""} after={page.title || ""} />}
    {fields.length > 0 && <dl className="fields">
      {fields.map(name => <div key={name}><dt className="mono">{name}</dt>
        <dd><Comparison before={format(previous[name])} after={format(current[name])} /></dd></div>)}
    </dl>}
    <Comparison before={value.content || ""} after={page.content || ""} />
    {value.content_hash && value.content_hash === page.content_hash && value.title === page.title &&
      <small>The current content matches this earlier version.</small>}
    <details>
      <summary>View saved version {number}</summary>
      <h3>{value.title}</h3>
      <p className="content-text">{value.content}</p>
      {value.extracted_data && <pre className="content-text">{JSON.stringify(value.extracted_data, null, 2)}</pre>}
    </details>
  </>;
}

export default function VersionHistory({ page }: { page: PageDetail }) {
  const [open, setOpen] = useState(false);
  const [number, setNumber] = useState(page.version_count - 1);
  return <section className="history">
    <div className="bar">
      <button type="button" className="link inline" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="clock" size={15} />Version history ({page.version_count})
      </button>
      {page.changed_at && <small>Last change {dateTime(page.changed_at)}</small>}
    </div>
    {open && <div className="history-body">
      {page.version_count > 2 && <div className="bar">
        <button className="btn" disabled={number <= 1} onClick={() => setNumber(number - 1)}>Older</button>
        <strong className="mono">v{number} → v{page.version_count}</strong>
        <button className="btn" disabled={number >= page.version_count - 1} onClick={() => setNumber(number + 1)}>Newer</button>
      </div>}
      <Snapshot key={number} page={page} number={number} />
    </div>}
  </section>;
}
