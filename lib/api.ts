import axios from "axios";
import { useAuthStore } from "./store";

const BASE = process.env.NEXT_PUBLIC_API_URL || "/api";

export const api = axios.create({ baseURL: BASE });

api.interceptors.request.use((config) => {
  if (typeof window !== "undefined") {
    const token = useAuthStore.getState().token;
    if (token) config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

export const SESSION_EXPIRED = "Your session has expired.";

export function getErrorMessage(error: unknown, fallback: string) {
  if (axios.isAxiosError(error)) {
    if (error.response?.status === 401 && error.config?.url !== "/token") {
      return SESSION_EXPIRED;
    }
    const detail = error.response?.data?.detail;
    if (typeof detail === "string" && detail.trim()) return detail;
    if (!error.response) return "Cannot reach the API. Check your connection and retry.";
  }
  return fallback;
}

export type ServiceState = "online" | "offline" | "unknown" | "inline";
export type ServiceHealth = Record<"database" | "redis" | "worker" | "beat", ServiceState>;

export async function serviceHealth() {
  const { data } = await api.get<ServiceHealth>("/health/services", { timeout: 10000 });
  return data;
}

export async function login(username: string, password: string) {
  const { data } = await api.post("/token", { username, password });
  return data.access_token as string;
}

export async function health() {
  const { data } = await api.get("/health", { timeout: 5000 });
  return data as { status: string };
}

export type ScrapeMode = "static" | "playwright" | "scroll" | "click_through" | "crawl" | "pagination";
export type NotificationMode = "off" | "changes" | "finished";

export interface Profile { username: string; admin: boolean }
export interface Account { id: string; username: string; enabled: boolean; created_at: string }
export interface WorkerReport {
  status: "online" | "unavailable" | "inline";
  workers: { name: string; active: number | null; capacity: number | null; uptime: number | null; received: number }[];
  limits: { soft_seconds: number; hard_seconds: number; memory_kib: number; tasks_per_child: number };
}

export const getProfile = async () => (await api.get<Profile>("/me")).data;
export const getWorkers = async () => (await api.get<WorkerReport>("/health/workers", { timeout: 10000 })).data;
export const getAccounts = async () => (await api.get<Account[]>("/accounts")).data;
export const createAccount = async (username: string, password: string) =>
  (await api.post<Account>("/accounts", { username, password })).data;
export const setAccess = async (id: string, enabled: boolean) =>
  (await api.patch<Account>("/accounts/" + id, { enabled })).data;

export interface ScrapeOptions {
  mode?: ScrapeMode;
  feed_selector?: string;
  max_scrolls?: number;
  item_selector?: string;
  detail_wait_selector?: string;
  max_items?: number;
  selectors?: Record<string, string>;
  max_pages?: number;
  max_depth?: number;
  next_selector?: string;
  notify_on?: NotificationMode;
}

export interface PreviewElement {
  tag: string;
  text: string;
  selector: string;
  group_selector: string;
  group_count: number;
}

export async function previewSelectors(url: string, browser: boolean) {
  const response = await api.post<{ elements: PreviewElement[]; url: string; truncated: boolean }>(
    "/selectors/preview", { url, browser },
  );
  return response.data;
}

export interface JobItem {
  job_id: number;
  url: string;
  mode: string;
  status: string;
  created_at: string;
  finished_at: string | null;
  error: string | null;
  progress: number;
  retry_of: number | null;
  can_retry: boolean;
  webhook_status?: "pending" | "delivered" | "failed" | "unchanged" | "unknown" | null;
}

export interface JobDetail extends JobItem {
  events: { created_at: string; status: string; message: string; progress: number }[];
  results: PageSummary[];
}

export function isActive(job: JobItem) {
  return ["queued", "running", "retrying"].includes(job.status);
}

export interface PageSummary {
  id: number;
  url: string;
  title: string;
  scraped_at: string;
  content_preview: string;
  has_extracted_data?: boolean;
  version_count: number;
  changed_at: string | null;
}

export interface ExtractedData {
  meta_description?: string;
  links?: string[];
  fields?: Record<string, string | string[] | null>;
}

export interface PageDetail {
  id: number;
  url: string;
  title: string;
  content: string;
  content_truncated: boolean;
  content_hash: string;
  extracted_data: ExtractedData | null;
  scraped_at: string;
  last_seen_at: string;
  version_count: number;
  changed_at: string | null;
}

export type PageVersion = Pick<PageDetail, "title" | "content" | "content_hash" | "extracted_data" | "content_truncated"> & {
  number: number;
  created_at: string;
};

export async function getVersion(id: number, number: number) {
  return (await api.get<PageVersion>(`/data/${id}/versions/${number}`)).data;
}

export interface StatsSummary {
  total_pages: number;
  total_jobs: number;
  jobs_by_status: {
    queued: number;
    running: number;
    retrying: number;
    skipped: number;
    cancelled: number;
    done: number;
    failed: number;
  };
  active_schedules: number;
  total_schedules: number;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  skip: number;
  limit: number;
}

export async function triggerScrape(url: string, options: ScrapeOptions = {}) {
  const { data } = await api.post<JobItem>("/scrape?background=true", { url, mode: "static", ...options });
  return data;
}

export async function getJobStatus(job_id: number) {
  const { data } = await api.get(`/status/${job_id}`);
  return data as JobDetail;
}

export async function cancelJob(id: number) {
  return (await api.post<JobItem>(`/jobs/${id}/cancel`)).data;
}

export async function retryJob(id: number) {
  return (await api.post<JobItem>(`/jobs/${id}/retry?background=true`)).data;
}

export async function listJobs(params: { status?: string; skip?: number; limit?: number } = {}) {
  const { data } = await api.get("/jobs", { params });
  return data as PaginatedResponse<JobItem>;
}

export async function getStats() {
  const { data } = await api.get("/stats");
  return data as StatsSummary;
}

export async function listPages(params: { q?: string; domain?: string; changed?: boolean; skip?: number; limit?: number } = {}) {
  const { data } = await api.get("/data", { params });
  return data as PaginatedResponse<PageSummary>;
}

export async function getPage(id: number) {
  const { data } = await api.get(`/data/${id}`);
  return data as PageDetail;
}

export async function deletePage(id: number) {
  const { data } = await api.delete(`/data/${id}`);
  return data as { id: number; status: string };
}

// ── Schedules ─────────────────────────────────────────────────────────────────

export interface CreateScheduleOptions extends ScrapeOptions {
  minute?: string;
  hour?: string;
  day_of_week?: string;
  day_of_month?: string;
  month_of_year?: string;
}

export interface Schedule extends Omit<ScrapeOptions, "mode"> {
  id: number;
  url: string;
  mode: string;
  cron: string;
  enabled: boolean;
  created_at: string;
  last_triggered_at: string | null;
}

export async function createSchedule(url: string, options: CreateScheduleOptions = {}) {
  const { data } = await api.post("/schedules", { url, mode: "static", ...options });
  return data as { id: number; status: string };
}

export async function listSchedules() {
  const { data } = await api.get("/schedules");
  return data as Schedule[];
}

export async function toggleSchedule(id: number, enabled: boolean) {
  const { data } = await api.patch(`/schedules/${id}`, null, { params: { enabled } });
  return data as { id: number; enabled: boolean };
}

export async function deleteSchedule(id: number) {
  const { data } = await api.delete(`/schedules/${id}`);
  return data as { id: number; status: string };
}

// ── Export ────────────────────────────────────────────────────────────────────

export type ExportFormat = "csv" | "json" | "md";

export async function downloadExport(format: ExportFormat = "csv", full = false) {
  const { data } = await api.post<{ ticket: string }>("/export/ticket", { format, full });
  // A form POST gives the response directly to the browser download manager.
  // The short-lived credential never enters a URL, browser history or a blob.
  const form = document.createElement("form");
  form.method = "POST";
  form.action = api.getUri({ url: "/export/download" });
  const input = document.createElement("input");
  input.type = "hidden";
  input.name = "ticket";
  input.value = data.ticket;
  form.appendChild(input);
  document.body.appendChild(form);
  try { form.submit(); } finally { form.remove(); }
  return format === "md" ? "Markdown" : format.toUpperCase();
}

export async function downloadCsv(full = false) {
  return downloadExport("csv", full);
}

export async function exportToS3(bucket?: string, key_prefix = "scraper-exports") {
  const { data } = await api.post("/export/s3", { bucket, key_prefix });
  return data as { bucket: string; key: string; url: string };
}
