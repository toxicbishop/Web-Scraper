# Web Scraper

![Python](https://img.shields.io/badge/Python-3776AB?style=flat&logo=python&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat&logo=typescript&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-000000?style=flat&logo=next.js&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white)
![Celery](https://img.shields.io/badge/Celery-37814A?style=flat&logo=celery&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-DC382D?style=flat&logo=redis&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=flat&logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat&logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

A web scraper with a FastAPI backend, async Celery task queue, Redis-backed deduplication and dynamic scheduling, PostgreSQL storage, and a Next.js dashboard.

## Stack

| Layer | Tech |
|---|---|
| Frontend | Next.js 16 + TypeScript + Tailwind CSS v4 |
| Scraping | Playwright (stealth) + BeautifulSoup + lxml + requests |
| Queue | Celery + Redis |
| Scheduling | celery-redbeat — dynamic cron schedules, no Beat restart needed |
| Deduplication | Redis hash hints (7-day TTL) checked against SQL rows |
| Storage | PostgreSQL via SQLAlchemy |
| Export | Streaming CSV, JSON, Markdown and S3 uploads |
| API | FastAPI + JWT auth + slowapi rate limiting |
| Infra | Docker Compose (postgres, redis, api, worker, beat, frontend) |

## Quick Start

### Full stack (Docker)

```bash
cp server/.env.example server/.env
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Put the generated value in `SECRET_KEY` in `server/.env`. Set `AUTH_USERNAME` and either `AUTH_PASSWORD_HASH` (run `python -m api.auth` from `server/`) or `AUTH_PASSWORD` for local testing. Use unquoted values. Docker Compose 2.30+ reads the file in raw mode so password hashes keep their dollar signs. Compose overrides the local SQLite and eager settings to use PostgreSQL, Redis and a worker. Set `RATE_LIMIT_DELAY` in the shell or root `.env` for the Docker worker.

```bash
docker compose up --build
```

The frontend container runs the production Next.js server and proxies `/api` to the API container. Put a TLS reverse proxy in front of the loopback-bound ports for a public deployment. Set `PUBLIC_FRONTEND_ORIGIN` to the public frontend origin when needed.

| Service | URL |
|---|---|
| API | http://localhost:8000 |
| API docs (Swagger) | http://localhost:8000/api/docs |
| Frontend | http://localhost:3000 |

### Local (without Docker)

Install Python 3.12, Node.js 24 and pnpm 12. Activate a Python virtual environment and run these commands from the repository root.

```bash
pnpm install --frozen-lockfile
python -m pip install -r server/requirements.txt httpx2
python -m playwright install chromium
```

Configure `server/.env` as above with the SQLite and eager settings from the example. Eager mode runs scrapes inside the API. Redis, a Celery worker and Beat are required for recurring jobs. To run with a standalone worker locally, set `CELERY_ALWAYS_EAGER=false` and use an absolute SQLite path or a shared PostgreSQL URL for every process.

For a local connection to [Render Postgres](https://render.com/docs/postgresql-creating-connecting), set `DATABASE_URL` in `server/.env` to the **External Database URL** from the database's Connect menu. Keep this value private and out of frontend variables. The Compose stack overrides this setting with its own PostgreSQL service. Back up an existing database before starting the API because it runs migrations automatically. Use dedicated disposable services for tests.

To use the configured Render database with Docker, explicitly select the override below. The API, worker and Beat then read `DATABASE_URL` from `server/.env`, and the local PostgreSQL service is not started.

```bash
docker compose -f docker-compose.yml -f compose.render.yml up -d --build --wait
```

The worker also receives the server environment file for webhook delivery and worker settings. Restrict access to that file on the host. Before starting against Render, back up the database and confirm the migration is intended for that database.

To check a running deployment, set `SMOKE_USERNAME` and `SMOKE_PASSWORD` in the shell and run the following command. It checks authentication, service health and the frontend proxy without modifying data.

```bash
python server/integration/stack_smoke.py --api http://127.0.0.1:8000 --frontend http://127.0.0.1:3000
```

Add `--exercise-schedule` to create, pause, resume and delete a test schedule. Add `--target https://your-public-test-site.example/` to submit a real scrape and wait for completion. This creates a job and may save pages. CI exercises the schedule lifecycle against disposable containers.

#### Installing Make (optional)

- **Windows**:
  ```powershell
  # Using Chocolatey
  choco install make

  # Or using winget
  winget install GnuWin32.Make

  # Or using Scoop
  scoop install make
  ```
- **macOS**:
  ```bash
  brew install make
  ```
- **Linux (Ubuntu/Debian)**:
  ```bash
  sudo apt update && sudo apt install make
  ```

---

#### Launch with `make` (One Command)

From the project root:
```bash
make demo
```
This single command:
1. Concurrently starts the **FastAPI backend** on `http://localhost:8000` (using SQLite and in-process scraping).
2. Concurrently starts the **Next.js frontend** on `http://localhost:3000`.
3. Displays unified, color-coded logs for both services in your terminal.

Simply click or navigate to **`http://localhost:3000`** in your browser to view the application! Press `Ctrl + C` anytime to stop both services.

#### Other `make` commands:
```bash
make backend   # Run only the FastAPI backend (http://localhost:8000)
make frontend  # Run only the Next.js frontend (http://localhost:3000)
make build     # Build the Next.js production bundle
make help      # Show all available make commands
```

#### Or Run Individual Services Manually
```bash
# Backend — terminal 1
cd server
python -m uvicorn api.main:app --reload

# Frontend — terminal 2
pnpm install
pnpm dev

# Optional: Celery worker (with Redis) — terminal 3
# On Windows, use --pool=solo
cd server
celery -A workers.tasks worker --pool=solo --loglevel=info

# Optional: Celery Beat (with Redis) — terminal 4
cd server
celery -A workers.tasks beat -S redbeat.RedBeatScheduler --loglevel=info
```

## Upgrading an existing database

Back up the database and stop the old API, workers and Beat before upgrading. Start the new API first and restart the other services after its health check passes. The API runs ordered SQLAlchemy migrations for SQLite and PostgreSQL at startup. To run them separately, use the same environment and database URL as the API, then run `python -m models.schema` from `server/`. Use an absolute SQLite path to avoid opening a different database.

Revision 4 adds an indexed hostname to saved pages, backfilling existing URLs in batches of 500. The Pages domain filter accepts a host or URL and matches the host and its subdomains, ignoring ports, paths and query strings.

The revision log is stored in `schema_migrations`. An SQLite write lock or PostgreSQL transaction advisory lock serializes simultaneous upgrades. The upgrade preserves page IDs, history and existing jobs. SQLite rebuilds the page table to replace the global URL constraint, so allow extra space for a copy. PostgreSQL replaces the constraint in place. The new indexes cover owner-specific jobs, pages, changes, content hashes, schedules and exports, plus job events and version lookups. To roll back, restore the backup with the previous application version.

## Accounts and workers

The environment login is the administrator and owns all pre-upgrade data. Open **Administration** to create a member account or disable access. Each member has a separate collection, history, job queue view, schedules and exports. Members can save the same URL independently. The administrator manages access without seeing members’ saved pages or job details. Passwords for new members must contain 12–512 characters and are stored as salted PBKDF2 hashes.

Disabling a member invalidates their sessions and unredeemed download tickets. Scheduled runs are skipped while disabled. Queued jobs check access when a worker picks them up. An already running job or download can finish. Re-enabling requires a fresh login and makes the existing workspace available again.

**Administration** also reports worker availability, active slots, uptime, tasks received and configured limits. For process limits, use Linux Celery prefork workers, as in Docker. Local inline mode and the Windows solo pool do not enforce prefork process limits. The soft timeout ends the attempt and records a failure. A periodic maintenance task recovers expired worker leases and unpublished jobs, with a limit of three recoveries. Child processes recycle after the configured number of tasks or when they exceed the memory threshold after a task. Compose also applies CPU and memory limits to the entire worker container.

Workers and API previews share a Redis request interval per normalized hostname. It applies across accounts, schemes and ports to static fetches, redirect hops and intercepted browser navigations. Browser assets and background requests are excluded. Redis keys expire automatically. A Redis outage stops distributed requests until a retry succeeds. Eager mode uses a process-local limiter. Set `RATE_LIMIT_DELAY` to zero only to disable pacing. Each page is limited to 2 MiB of fetched HTML or serialized browser markup. Scroll and click-through jobs allow up to 100 steps each.

## API Reference

The paths below are relative to `/api`. Send `Authorization: Bearer <token>` for authenticated requests. Login, root service info and liveness probes are public. Browser downloads use a short-lived ticket.

### Auth

```
POST /token
  body:    { "username": "<username>", "password": "<password>" }
  returns: { "access_token": "..." }
GET /me                    current username and admin flag
GET /accounts              list members (admin)
POST /accounts             create a member with username and password (admin)
PATCH /accounts/{id}       change access with { "enabled": false } (admin)
```

### Scraping

Six modes are supported. `mode` defaults to `static` if omitted.

```
POST /scrape
  body: {
    "url": "https://example.com",
    "mode": "static" | "playwright" | "scroll" | "click_through" | "crawl" | "pagination",

    "max_pages": 10,       // crawl and pagination, including the starting page
    "max_depth": 1,        // crawl only
    "next_selector": "a.next",  // pagination only, omit for automatic detection
    "notify_on": "off" | "changes" | "finished",

    // scroll mode
    "feed_selector": "body",   // CSS selector of the scrollable container
    "max_scrolls": 10,

    // click_through mode
    "item_selector": "a.result",   // required for click_through
    "detail_wait_selector": "h1",
    "max_items": 10,

    // optional structured CSS field extraction
    "selectors": { "heading": "h1", "price": ".price" }
  }
  returns: { "job_id": 1, "task_id": "...", "status": "queued", "mode": "static" }

GET  /status/{job_id}     status, progress, execution log and saved page previews
GET  /jobs                list crawl jobs (?status=done&skip=0&limit=20)
POST /jobs/{id}/cancel    cancel a queued, running or retrying job
POST /jobs/{id}/retry     create a new run from the original settings
GET  /stats               aggregate page, job, and schedule counts
POST /selectors/preview   generate CSS options from { "url": "...", "browser": false }
GET  /data                search/list scraped pages (?q=&domain=&changed=false&skip=0&limit=20)
GET  /data/{page_id}      full content and extracted_data of a page
GET  /data/{page_id}/versions           newest first (?skip=0&limit=20)
GET  /data/{page_id}/versions/{number}  retrieve a saved snapshot, starting at 1
DELETE /data/{page_id}    delete a scraped page and its version history
```

### Monitoring a scrape

Open **New scrape** to start a job or expand a row in **Jobs**. The activity panel refreshes every 1.5 seconds during a run. The progress bar tracks worker stages, including scroll and item steps. The execution log shows the latest 200 events. Preview up to 20 saved results and expand them to see the full text, links and extracted fields. Deleted or replaced page versions are excluded.

Cancellation takes effect at the next worker checkpoint. An in-flight network request may finish, and existing results stay saved. Retrying a finished job creates a new job with a `retry_of` reference, leaving the previous run intact. Jobs created before the settings migration have no stored configuration and cannot be retried automatically. Restart the API and workers together when upgrading.

The dashboard requests `?background=true` on scrape and retry so local eager mode can return a job ID before work finishes. These local background tasks run inside the API and require it to stay running. Docker uses the Celery queue.

| Mode | When to use |
|---|---|
| `static` | Plain HTML pages — fastest, no browser overhead |
| `playwright` | JS-rendered pages; uses stealth args and randomised UA |
| `scroll` | Scroll the document or a selected feed until the bottom stays stable |
| `click_through` | List views where each item must be opened for full data |
| `crawl` | Visit linked HTML pages breadth-first, with a depth limit |
| `pagination` | Follow successive HTML links in an ordered list of results |

Browser modes check the main document's HTTP status before saving. A failed image or embedded frame does not invalidate a successful main page. The default scroll selector uses the document's scrolling element. For a nested feed, enter its CSS selector.

Click-through uses the final list URL after redirects. An item that opens a new page keeps its destination URL. Inline items use a fragment based on `data-id`, `data-item-id` or `id` when available, falling back to the position in the list. Without stable identifiers, reordering can change which item a position refers to. A failed detail is logged and other items can still be saved.

### Crawling and pagination

Use **New scrape** for a single run or **Schedules** for recurring checks. Both accept the same extraction, traversal and notification options. For example, the following request to `POST /api/scrape` checks up to eight pages within two links of the starting page.

```json
{
  "url": "https://example.org/guides/",
  "mode": "crawl",
  "max_pages": 8,
  "max_depth": 2,
  "selectors": { "heading": "h1" }
}
```

The starting page is depth 0. The maximum depth is 5 and the page budget is 1–50, including failed fetches. Both modes use static HTML, respect the fetch delay, ignore fragments and stay on the starting scheme, host and port, including redirects. Enter the final site URL if the starting URL redirects to a different origin. Pages are limited to 2 MiB each. A failed starting request can retry. Later request failures are logged and other queued pages can still be saved.

**Pagination** looks for `rel="next"`, Next labels, forward arrows and numbered pages with a marked current page. Supply a CSS selector for a link with an `href` to override detection. Pagination ends when the next link is missing, repeats, leaves the origin or reaches the budget. Use **Scroll** or **Click through** for JavaScript-only controls.

### Picking fields and tracking changes

Enter the target URL and choose **Pick visually**. Choose text, name the field and click **Add field**. Use **All matches** for repeated elements or edit the generated JSON. The picker shows a read-only text preview of the starting page, limited to 150 elements and 40 nesting levels. Browser, scroll and click-through modes use the initially rendered DOM before any scrolls or clicks. The preview does not create a job or save a page.

Field selectors are checked when submitting a job or schedule. An invalid selector returns a field-specific error. A valid selector with no matching text returns null.

Each URL starts at version 1. A different title, normalized page text or extracted field set creates a new snapshot, even when the page reverts. Keep selectors consistent across runs to avoid configuration changes triggering alerts. Links and metadata alone do not trigger a new version. The comparison hash and new snapshots include the full normalized text within the existing 2 MiB document limit. Older versions may end at 50,000 characters. A matching revisit can restore the full text of a clipped current snapshot without creating a change. Unavailable historical text cannot be reconstructed.

Open **Pages** and enable **Changed pages only** to see pages with more than one version, newest change first. Expand a page and choose **Version history** to compare earlier text and fields against the current version. The highlights mark the span between matching beginnings and endings. Versions are retained until the page is deleted. Exports contain the current pages. Restart the API and workers together after upgrading. The API adds the new tables and columns at startup and existing pages become the baseline for future changes.

### Webhook notifications

Set `WEBHOOK_URL` in `server/.env` for the API and workers, then restart them. Use a public HTTPS receiver you control. Leave notifications off unless you want to send job URLs and change details to this receiver. Choose **When saved content changes** (`changes`) for one notification per run that saved changes to existing pages, or **After every run** (`finished`) for every final status, including failures and cancellations. Both options also work on schedules and retries.

```json
{
  "event": "page.changed",
  "job_id": 42,
  "url": "https://example.org/guides/",
  "status": "done",
  "finished_at": "2026-12-27T02:15:00Z",
  "changes": [{ "page_id": 8, "version": 2, "url": "https://example.org/guides/start" }]
}
```

The `finished` event is named `job.finished`. If `WEBHOOK_SECRET` is set, verify `X-Scraper-Signature` as `sha256=` followed by the lowercase hexadecimal HMAC-SHA256 of the raw POST body. Delivery is best effort, with one attempt, no redirects, a 3-second connect timeout and a 5-second read timeout. Only a 2xx response counts as delivered. Check `webhook_status` on the job or the execution log. Delivery failure leaves the scrape outcome intact.

### Scheduling

Schedules use Celery crontab syntax in UTC. Invalid expressions return 400. Redis write failures return 503 and leave the prior SQL state intact. RedBeat checks for updates every five seconds.

```
POST   /schedules           create a recurring scrape
  body: {
    "url": "https://example.com",
    "mode": "static",
    "minute": "*/15",   // every 15 minutes
    "hour": "*",
    "day_of_week": "*",
    "day_of_month": "*",
    "month_of_year": "*"
  }
  returns: { "id": 1, "status": "scheduled" }

GET    /schedules           list all schedules
PATCH  /schedules/{id}      enable or disable  (?enabled=true|false)
DELETE /schedules/{id}      remove schedule and cancel the Beat entry
```

### Export

```
GET  /export          export scraped pages (?format=csv|json|md&full=false|true)
POST /export/ticket   request a browser download with { "format": "csv", "full": false }
POST /export/download submit the ticket as a form field called ticket
POST /export/s3       upload CSV to S3
  body: { "bucket": "my-bucket", "key_prefix": "scraper-exports" }
  returns: { "bucket": "...", "key": "...", "url": "..." }
```

The browser hands the response to its native download manager using a 60-second ticket bound to the account and export options. The ticket travels in the POST body. API clients can still use authenticated `GET /export`. The page detail API, version API, JSON and full CSV include `content_truncated` to flag clipped legacy text. Markdown and the dashboard show a warning for those records. Preview CSV and S3 retain the 500-character preview. Exports read up to 8 full pages or 100 preview rows at a time in descending ID order and release the database connection between batches. Updates or deletions during the export may affect later batches. Newer IDs are excluded after the first batch.

Configure AWS credentials or an IAM role and set `S3_BUCKET`. Members upload only to the configured bucket under `accounts/<account-id>/`. The administrator may also specify a bucket. Uploads stream into boto3 without a full temporary CSV. The bucket and webhook receiver are server-managed destinations. Configure their access controls separately.

### Health

```
GET /health            API liveness, also available at /health outside the API prefix
GET /health/services   authenticated database, Redis, worker and Beat status
GET /health/workers    admin-only worker utilization and resource limits
```

The dashboard checks services every 30 seconds. The database probe executes a query, the worker probe waits for a Celery ping, and the Beat probe checks the RedBeat lock (up to 30 seconds of lag). `inline` means the API runs scrapes itself. `unknown` means the service could not be checked.

## Tests

```bash
python -m unittest discover -s server/tests -v
pnpm run lint
pnpm run build
python server/e2e/dashboard.py
python server/e2e/scraping.py
```

The scraping test uses a real browser with local fixture responses and a temporary SQLite database. The dashboard test runs the production build on port 18645 using simulated API responses at desktop and phone widths. Install Chromium with `python -m playwright install chromium` or set `BROWSER_CHANNEL=chrome` to use an installed Chrome browser.

For the integration suite, set `SCRAPER_TEST_DATABASE` and `SCRAPER_TEST_REDIS` to dedicated test PostgreSQL and Redis URLs. Run `python -m unittest discover -s server/integration -v` in a separate process. CI starts both services automatically.

## Architecture

![Web Scraper Architecture](public/Web-Scraper-Architecture.png)
*System architecture overview illustrating API request flows, worker execution, deduplication, storage, and dynamic scheduling.*

```
POST /scrape
    └── ScrapeJob created (PostgreSQL)
    └── scrape_url.delay() --> Celery worker
            └── fetch_page_static()          mode=static
                fetch_page()                 mode=playwright  (stealth UA, jitter)
                fetch_infinite_scroll()      mode=scroll      (scroll loop)
                fetch_with_click_through()   mode=click_through
            └── parse_html() --> { url, title, content, hash }
            └── is_low_quality()? --> reject if no title and <40 chars content
            └── Check current SQL rows per account, with Redis hints
            └── save_page() --> PostgreSQL
            └── mark_seen() --> Redis TTL

POST /schedules
    └── validate options and cron, flush pending SQL row
    └── upsert_beat_entry() --> save to Redis before committing SQL
            └── RedBeat fires run_scheduled_scrape on cron
                    └── creates ScrapeJob --> scrape_url.delay()

GET /export
    └── pages_to_csv() --> StreamingResponse (text/csv)

POST /export/s3
    └── pages_to_csv() --> boto3 s3.upload_fileobj()
```

## Features

- **Six scrape modes** — static, Playwright, infinite scroll, click through, crawling and pagination
- **Change tracking** — version history, field comparisons and optional webhook notifications
- **Anti-detection layer** — `--disable-blink-features=AutomationControlled`, rotating User-Agent pool, randomised jitter between page actions, randomised viewport per session
- **Data-quality gate** — results with no title and under 40 characters of content are rejected before dedup or storage; catches silent blocks, captcha redirects, and failed renders
- **Deduplication** — Redis remembers SHA-256 hashes for seven days. A matching current SQL row suppresses duplicate content at a new URL in the same account, even on a cache miss or concurrent first writes. Existing URLs refresh in place, including when content reverts.
- **Dynamic scheduling** — SQL owns schedules and RedBeat fires them from Redis. Maintenance repairs missing or stale entries. Pausing or resuming a schedule invalidates older queued triggers. Redelivered triggers reuse the original job. Manage schedules through the `/schedules` UI.
- **Exports** — use `/exports` to download CSV, JSON or Markdown, or upload CSV to Amazon S3. All saved pages are included, regardless of search filters.
- **Retry logic** — Celery retries temporary failures such as timeouts, HTTP 429 and server errors up to three times at 10-second intervals. Permanent errors such as HTTP 404 and oversized documents stop immediately. Jobs stay active during retries. No usable pages yields `skipped`. Failed dispatch returns 503 and records a failed job.
- **JWT auth** — stateless token auth on all data and schedule endpoints
- **Rate limiting** — configurable delay before each fetch in the fetcher; slowapi on the API (10 req/min on `/scrape`, 30 req/min on `/data`)
- **Incremental scraping** — `last_seen_at` updated on re-visits; content updated in place, not duplicated
- **Docker Compose** — after configuring credentials, `docker compose up --build` starts all six services

## Deployment & Export Workflows (AWS)

Pre-made GitHub Actions workflows are included under `.github/workflows/` (manual dispatch by default so they do not fail before secrets are configured):

| Workflow | File | Purpose | Required Secrets |
|---|---|---|---|
| Deploy to EC2 | `.github/workflows/deploy-ec2.yml` | Fetches the chosen branch, builds images, stops old backend processes and starts the API before workers and Beat. Set `deploy_frontend=false` for Vercel. | `EC2_HOST`, `EC2_SSH_KEY` (optional: `EC2_KNOWN_HOSTS`; vars: `EC2_USER`, `EC2_PORT`, `EC2_APP_DIR`, `USE_RENDER_DATABASE`) |
| Export to S3 Bucket | `.github/workflows/s3-export.yml` | Authenticates against `POST /api/token`, triggers `POST /api/export/s3`, and optionally verifies the uploaded object in S3 via AWS OIDC | `API_URL`, `AUTH_USERNAME`, `AUTH_PASSWORD` (optional vars: `S3_BUCKET`, `S3_KEY_PREFIX`, `AWS_REGION`; secret: `AWS_ROLE_TO_ASSUME`) |

Both workflows contain commented-out `push` / `schedule` triggers you can uncomment once repository secrets are set.

Set the repository variable `USE_RENDER_DATABASE=true` to select the Render Compose override during EC2 deployment. The host must already have the correct `server/.env` and a database backup.

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `DATABASE_URL` | yes | PostgreSQL connection string |
| `REDIS_URL` | yes | Redis connection string |
| `SECRET_KEY` | yes | JWT signing secret |
| `AUTH_USERNAME` | yes | API login username |
| `AUTH_PASSWORD_HASH` | yes* | PBKDF2 password hash (`python -m api.auth`); `*` or set `AUTH_PASSWORD` |
| `FRONTEND_ORIGIN` | no | CORS allowed origin (default: http://localhost:3000) |
| `RATE_LIMIT_DELAY` | no | Seconds between requests per hostname, default 1.5. Set in the root environment for Compose. |
| `WORKER_CONCURRENCY` | no | Child processes per worker, default 2 |
| `WORKER_MEMORY_KIB` | no | Per-child memory recycling threshold, default 524288 KiB |
| `WORKER_TASKS_PER_CHILD` | no | Recycle each child after 100 tasks by default |
| `SCRAPE_SOFT_LIMIT_SECONDS` | no | Prefork soft timeout, default 300 seconds |
| `SCRAPE_HARD_LIMIT_SECONDS` | no | Must exceed the soft timeout, default 330 seconds |
| `WORKER_CONTAINER_MEMORY` / `WORKER_CONTAINER_CPUS` | no | Compose worker container limits, default 2 GiB and 2 CPUs. Set in the root environment. |
| `WEBHOOK_URL` | notifications only | Public notification endpoint configured on both API and worker |
| `WEBHOOK_SECRET` | no | Shared signing secret for the receiver |
| `AWS_ACCESS_KEY_ID` | S3 only | AWS credentials for S3 export |
| `AWS_SECRET_ACCESS_KEY` | S3 only | AWS credentials for S3 export |
| `AWS_REGION` | S3 only | AWS region (default: us-east-1) |
| `S3_BUCKET` | S3 only | Default bucket for `/export/s3` |

## License

This project is licensed under the [MIT License](LICENSE).
