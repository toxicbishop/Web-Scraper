"use client";
import { useCallback, useRef, useState } from "react";
import { NotificationMode, PreviewElement, previewSelectors, ScrapeMode, ScrapeOptions } from "@/lib/api";
import { useResource } from "@/lib/useResource";
import { Icon, Notice } from "./Console";

export const selectorError = 'Use a JSON object of CSS selectors, such as {"heading":"h1"}.';

function parseSelectors(raw: string): Record<string, string> {
  const result = JSON.parse(raw.trim() || "{}");
  if (!result || typeof result !== "object" || Array.isArray(result) ||
      Object.entries(result).some(([key, value]) => !key.trim() || typeof value !== "string" || !value.trim())) {
    throw new Error(selectorError);
  }
  return result;
}

export function readOptions(form: FormData, mode: ScrapeMode): ScrapeOptions {
  const text = (key: string) => String(form.get(key) || "").trim();
  const options: ScrapeOptions = { mode, notify_on: text("notify_on") as NotificationMode };
  if (text("selectors")) options.selectors = parseSelectors(text("selectors"));
  if (mode === "crawl" || mode === "pagination") options.max_pages = Number(text("max_pages"));
  if (mode === "crawl") options.max_depth = Number(text("max_depth"));
  if (mode === "pagination") options.next_selector = text("next_selector") || undefined;
  if (mode === "scroll") {
    options.feed_selector = text("feed");
    options.max_scrolls = Number(text("scrolls"));
  }
  if (mode === "click_through") {
    options.item_selector = text("item");
    options.detail_wait_selector = text("detail");
    options.max_items = Number(text("items"));
  }
  return options;
}

function Picker({ url, mode, close, add, names, setNext }: {
  url: string; mode: ScrapeMode; close: () => void;
  add: (key: string, css: string) => void; names: string[]; setNext: (css: string) => void;
}) {
  const browser = ["playwright", "scroll", "click_through"].includes(mode);
  const load = useCallback(() => previewSelectors(url, browser), [url, browser]);
  const { value, error, refresh } = useResource(load, true);
  const [selected, select] = useState<PreviewElement>();
  const [group, setGroup] = useState(false);
  const [name, setName] = useState("");
  const [query, setQuery] = useState("");
  const elements = value?.elements.filter(el => el.text.toLowerCase().includes(query.toLowerCase().trim()));
  const selector = group ? selected?.group_selector : selected?.selector;
  const used = names.includes(name.trim());

  return <div className="stack" onKeyDown={e => {
    if (e.key === "Enter" && e.target instanceof HTMLInputElement) e.preventDefault();
  }}>
    <div className="bar">
      <h2>Pick a field</h2>
      <button type="button" className="icon-btn" onClick={close} aria-label="Close preview"><Icon name="close" /></button>
    </div>
    <Notice error={error} retry={refresh} />
    {!value && !error && <p role="status">Loading a read-only preview…</p>}
    {value && <>
      <div>
        <p>Pick text from the starting page to generate a CSS selector.</p>
        <p className="url truncate">{value.url}</p>
      </div>
      <input type="search" aria-label="Find text in preview" placeholder="Find text in preview" value={query}
        onChange={e => setQuery(e.target.value)} />
      <div className="selector-preview">
        {elements?.map(el => <button type="button" key={el.selector} data-tag={el.tag}
          aria-pressed={selected === el || (group && selected?.group_selector === el.group_selector)}
          onClick={() => { select(el); setGroup(false); }}>
          <small className="mono">{el.tag}</small><span>{el.text}</span>
        </button>)}
        {!elements?.length && <p className="padded">{query ? "No matching text." : "No text found. Try a different mode or enter CSS manually."}</p>}
      </div>
      {value.truncated && <small>Preview limited to the first 150 text elements and 40 levels.</small>}
      {selected && selector && <>
        <div className="bar">
          <code className="selector-value mono">{selector}</code>
          {selected.group_count > 1 && <label className="inline">
            <input type="checkbox" checked={group} onChange={e => setGroup(e.target.checked)} />
            All {selected.group_count} matches
          </label>}
        </div>
        <div className="bar">
          <label className="grow">Field name<input placeholder="e.g. price" value={name} onChange={e => setName(e.target.value)} /></label>
          <button type="button" className="btn primary self-end" disabled={!name.trim()} onClick={() => add(name.trim(), selector)}>
            {used ? "Replace field" : "Add field"}
          </button>
        </div>
        {mode === "pagination" && selected.tag === "a" &&
          <button type="button" className="btn" onClick={() => setNext(selector)}>Use as next page link</button>}
      </>}
    </>}
  </div>;
}

export default function Options({ mode }: { mode: ScrapeMode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [selectors, setSelectors] = useState("");
  const [next, setNext] = useState("");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<{ url: string; fields: Record<string, string> }>();

  function open(form: HTMLFormElement) {
    const input = form.elements.namedItem("url") as HTMLInputElement;
    if (!input.reportValidity()) return;
    try {
      setPreview({ url: input.value.trim(), fields: parseSelectors(selectors) });
      setError("");
      dialog.current?.showModal();
    } catch { setError(selectorError); }
  }

  const close = () => dialog.current?.close();
  return <>
    {mode === "scroll" && <div className="pair">
      <label>Feed selector<input name="feed" required defaultValue="body" /></label>
      <label>Max scrolls<input name="scrolls" type="number" required min={1} max={100} defaultValue={10} /></label>
    </div>}
    {mode === "click_through" && <>
      <label>Item selector<input name="item" placeholder="a.product" required /></label>
      <div className="pair">
        <label>Wait for selector<input name="detail" required defaultValue="h1" /></label>
        <label>Max items<input name="items" type="number" required min={1} max={100} defaultValue={10} /></label>
      </div>
    </>}
    {(mode === "crawl" || mode === "pagination") && <div>
      <div className="pair">
        <label>Max pages<input name="max_pages" type="number" required min={1} max={50} defaultValue={10} /></label>
        {mode === "crawl" ? <label>Max depth<input name="max_depth" type="number" required min={0} max={5} defaultValue={1} /></label>
          : <label>Next page selector<input name="next_selector" placeholder="Auto-detect" value={next} onChange={e => setNext(e.target.value)} /></label>}
      </div>
      <p className="hint">Follows HTML links on the same origin. {mode === "crawl"
        ? "Depth 0 saves only the starting page. Each link adds one level, up to 5."
        : "Leave the selector blank to detect Next links automatically."} Up to 50 pages.</p>
    </div>}
    <div className="selector-editor">
      <div className="bar">
        <label htmlFor="selectors">CSS selectors <small>Optional JSON</small></label>
        <button type="button" className="btn" onClick={e => open(e.currentTarget.form!)}><Icon name="click" size={15} />Pick visually</button>
      </div>
      <textarea name="selectors" id="selectors" rows={3} className="mono" placeholder={'{"heading":"h1","price":".price"}'}
        value={selectors} onChange={e => { setSelectors(e.target.value); setError(""); }} />
      <Notice error={error} />
      <dialog className="picker panel padded" aria-label="Selector builder" ref={dialog} onClose={() => setPreview(undefined)}>
        {preview && <Picker mode={mode} url={preview.url} names={Object.keys(preview.fields)} close={close}
          add={(key, css) => { setSelectors(JSON.stringify({ ...preview.fields, [key]: css }, null, 2)); close(); }}
          setNext={css => { setNext(css); close(); }} />}
      </dialog>
    </div>
    <label>Webhook notifications
      <select name="notify_on" defaultValue="off">
        <option value="off">Off</option>
        <option value="changes">When saved content changes</option>
        <option value="finished">After every run</option>
      </select>
      <span className="hint">Uses the webhook URL configured on the server.</span>
    </label>
  </>;
}
