"use client";
import { useState } from "react";
import Link from "next/link";
import { downloadExport, exportToS3, ExportFormat, getErrorMessage, getStats } from "@/lib/api";
import { useAuthStore } from "@/lib/store";
import { useAccount } from "@/components/Workspace";
import { useResource } from "@/lib/useResource";
import { Empty, Header, Icon, Notice, SignedOut } from "@/components/Console";

const formats: [ExportFormat, string, string][] = [
  ["csv", "CSV", "Spreadsheet rows, including metadata and extracted fields."],
  ["json", "JSON", "Saved text, structured fields and links for each page."],
  ["md", "Markdown", "Readable document with page headings, URLs and content."],
];

export default function ExportsPage() {
  const { token } = useAuthStore();
  const { profile } = useAccount();
  const { value, error, refresh } = useResource(getStats, !!token, 15000);
  const [format, setFormat] = useState<ExportFormat>("csv");
  const [full, setFull] = useState(false);
  const [busy, setBusy] = useState<"download" | "s3" | null>(null);
  const [message, setMessage] = useState("");
  const [problem, setProblem] = useState("");

  async function run(type: "download" | "s3", form?: FormData) {
    setBusy(type);
    setMessage("");
    setProblem("");
    try {
      if (type === "download") {
        const file = await downloadExport(format, format === "csv" && full);
        setMessage(file + " download requested. Check your browser’s downloads.");
      } else {
        const bucket = String(form?.get("bucket") || "").trim();
        const prefix = String(form?.get("prefix") || "").trim() || "scraper-exports";
        const result = await exportToS3(bucket || undefined, prefix);
        setMessage("Uploaded to s3://" + result.bucket + "/" + result.key);
      }
    } catch (err) { setProblem(getErrorMessage(err, "Export failed. Please retry.")); }
    finally { setBusy(null); }
  }

  const blocked = !!busy || !value?.total_pages;
  return <>
    <Header title="Exports" description="Download your collection or send a CSV file to Amazon S3.">
      {token && <Link className="btn" href="/pages"><Icon name="pages" />View pages</Link>}
    </Header>
    {!token ? <SignedOut /> : <>
      <Notice error={error} retry={refresh} />
      {value?.total_pages === 0 && <Empty>No pages to export. <Link href="/scrape" className="link">Start a scrape</Link></Empty>}
      <Notice error={problem} />
      {message && <p className="success-note" role="status">{message}</p>}
      <div className="split">
        <section className="panel padded stack">
          <div><h2>Download a file</h2>
            <p>Includes {value?.total_pages === 1 ? "1 saved page" : `all ${value?.total_pages ?? "…"} saved pages`}, regardless of search filters.</p></div>
          <fieldset className="formats">
            <legend>File format</legend>
            {formats.map(([id, label, description]) =>
              <label className="choice" key={id}>
                <input type="radio" name="format" aria-label={label} checked={format === id} onChange={() => setFormat(id)} />
                <strong>{label}</strong><small>{description}</small>
              </label>
            )}
          </fieldset>
          {format === "csv" && <label className="inline">
            <input type="checkbox" checked={full} onChange={e => setFull(e.target.checked)} />
            Include all saved text instead of 500-character previews
          </label>}
          <button className="btn primary" disabled={blocked} onClick={() => run("download")}>
            <Icon name="exports" />{busy === "download" ? "Preparing file…" : "Download " + formats.find(([id]) => id === format)?.[1]}
          </button>
        </section>
        <form className="panel padded stack" onSubmit={event => {
          event.preventDefault();
          void run("s3", new FormData(event.currentTarget));
        }}>
          <div><h2>Amazon S3</h2>
            <p>Upload a CSV of all saved pages with 500-character previews. Uses the server’s AWS credentials.</p></div>
          {profile?.admin ? <label>Bucket <small>Optional</small>
            <input name="bucket" placeholder="Use configured bucket" />
          </label> : <small>Files go to your account’s folder in the configured bucket.</small>}
          <label>Key prefix<input name="prefix" defaultValue="scraper-exports" /></label>
          <button className="btn" disabled={blocked}>
            <Icon name="go" />{busy === "s3" ? "Uploading…" : "Upload CSV to S3"}
          </button>
        </form>
      </div>
    </>}
  </>;
}
