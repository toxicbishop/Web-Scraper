"use client";
import { useState } from "react";
import { getErrorMessage, ExtractedData, getPage } from "@/lib/api";

interface Props {
  id: number;
  url: string;
  title: string;
  scraped_at: string;
  content_preview: string;
  has_extracted_data?: boolean;
  onDelete?: (id: number) => Promise<void> | void;
}

export default function PageRow({
  id,
  url,
  title,
  scraped_at,
  content_preview,
  has_extracted_data,
  onDelete,
}: Props) {
  const [expanded, setExpanded] = useState(false);
  const [showFullText, setShowFullText] = useState(false);
  const [full, setFull] = useState<string | null>(null);
  const [extracted, setExtracted] = useState<ExtractedData | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [deleting, setDeleting] = useState(false);

  async function loadFull() {
    if (full !== null) {
      setExpanded(!expanded);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const d = await getPage(id);
      setFull(d.content);
      setExtracted(d.extracted_data);
      setExpanded(true);
    } catch (err) { setError(getErrorMessage(err, "Unable to load page details.")); }
    finally { setLoading(false); }
  }

  async function handleDelete(e: React.MouseEvent) {
    e.stopPropagation();
    if (!onDelete || deleting) return;
    setDeleting(true);
    try {
      await onDelete(id);
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="border rounded-md overflow-hidden" style={{ borderColor: "var(--border)", background: "var(--panel)" }}>
      <div
        className="flex items-start gap-3 px-4 py-3 cursor-pointer transition-colors hover:brightness-110"
        onClick={loadFull}
      >
        <span className="w-1.5 h-1.5 rounded-full mt-1.5 flex-shrink-0" style={{ background: "var(--success)" }} />
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 min-w-0">
            <p className="text-sm font-medium truncate" style={{ color: "var(--text-primary)" }}>
              {title || "untitled"}
            </p>
            {has_extracted_data && (
              <span
                className="mono text-[10px] px-1.5 py-0.5 rounded flex-shrink-0"
                style={{ border: "1px solid var(--border-strong)", color: "var(--accent)" }}
              >
                structured
              </span>
            )}
          </div>
          <p className="mono text-[11px] truncate mt-0.5" style={{ color: "var(--text-muted)" }}>
            {url}
          </p>
        </div>
        <span className="mono text-[11px] flex-shrink-0" style={{ color: "var(--text-muted)" }}>
          {new Date(scraped_at).toLocaleDateString()}
        </span>
        {onDelete && (
          <button
            onClick={handleDelete}
            disabled={deleting}
            className="mono text-[11px] flex-shrink-0 disabled:opacity-40"
            style={{ color: "var(--danger)" }}
          >
            {deleting ? "…" : "del"}
          </button>
        )}
        <span className="mono text-[11px] flex-shrink-0" style={{ color: "var(--text-muted)" }}>
          {loading ? "..." : expanded ? "−" : "+"}
        </span>
      </div>

      {error && <p role="alert" className="mono text-xs px-4 pb-3" style={{ color: "var(--danger)" }}>{error}</p>}
      {expanded && (
        <div className="border-t px-4 py-3 space-y-3" style={{ borderColor: "var(--border)" }}>
          {extracted?.meta_description && (
            <p className="mono text-[11px]" style={{ color: "var(--text-muted)" }}>
              meta: {extracted.meta_description}
            </p>
          )}

          {extracted?.fields && Object.keys(extracted.fields).length > 0 && (
            <div className="rounded p-2.5 space-y-1" style={{ background: "var(--bg)", border: "1px solid var(--border)" }}>
              <p className="mono text-[10px] uppercase tracking-wider" style={{ color: "var(--text-muted)" }}>
                extracted fields
              </p>
              {Object.entries(extracted.fields).map(([key, value]) => (
                <p key={key} className="mono text-[11px] break-words" style={{ color: "var(--text-secondary)" }}>
                  <span style={{ color: "var(--accent)" }}>{key}:</span>{" "}
                  {Array.isArray(value) ? value.join(", ") : value ?? "—"}
                </p>
              ))}
            </div>
          )}

          <p
            className={`text-[13px] leading-relaxed whitespace-pre-wrap ${showFullText ? "" : "line-clamp-6"}`}
            style={{ color: "var(--text-secondary)" }}
          >
            {full || content_preview}
          </p>

          {extracted?.links && extracted.links.length > 0 && (
            <div>
              <p className="mono text-[10px] uppercase tracking-wider mb-1" style={{ color: "var(--text-muted)" }}>
                links ({extracted.links.length})
              </p>
              <div className="max-h-24 overflow-y-auto space-y-0.5">
                {extracted.links.slice(0, 10).map((link) => (
                  <a
                    key={link}
                    href={link}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="mono text-[11px] block truncate"
                    style={{ color: "var(--info)" }}
                  >
                    {link}
                  </a>
                ))}
              </div>
            </div>
          )}

          <div className="flex items-center gap-4">
            <button
              onClick={() => setShowFullText(!showFullText)}
              className="mono text-[11px]"
              style={{ color: "var(--text-secondary)" }}
            >
              {showFullText ? "collapse text" : "show full text"}
            </button>
            <a
              href={url}
              target="_blank"
              rel="noopener noreferrer"
              className="mono text-[11px]"
              style={{ color: "var(--info)" }}
            >
              open source →
            </a>
          </div>
        </div>
      )}
    </div>
  );
}
