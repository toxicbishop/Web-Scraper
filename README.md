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
| Export | CSV stream download + S3 upload via boto3 |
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

## API Reference

The paths below are relative to `/api`. All data and service checks require `Authorization: Bearer <token>`. Login, the root service info and liveness probes are public.

### Auth

```
POST /token
  body:    { "username": "<AUTH_USERNAME>", "password": "<password>" }
  returns: { "access_token": "..." }
```

### Scraping

Four modes are supported. `mode` defaults to `static` if omitted.

```
POST /scrape
  body: {
    "url": "https://example.com",
    "mode": "static" | "playwright" | "scroll" | "click_through",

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
GET  /data                search/list scraped pages (?q=&domain=&skip=0&limit=20)
GET  /data/{page_id}      full content and extracted_data of a page
DELETE /data/{page_id}    delete a scraped page
```

### Monitoring a scrape

Open **New scrape** to start a job or expand a row in **Jobs**. The activity panel refreshes every 1.5 seconds during a run. The progress bar tracks worker stages, including scroll and item steps. The execution log shows the latest 200 events. Preview up to 20 saved results and expand them to see the full text, links and extracted fields. Deleted or replaced page versions are excluded.

Cancellation takes effect at the next worker checkpoint. An in-flight network request may finish, and existing results stay saved. Retrying a finished job creates a new job with a `retry_of` reference, leaving the previous run intact. Jobs created before the settings migration have no stored configuration and cannot be retried automatically. Restart the API and workers together when upgrading.

The dashboard requests `?background=true` on scrape and retry so local eager mode can return a job ID before work finishes. These local background tasks run inside the API and require it to stay running. Docker uses the Celery queue.

| Mode | When to use |
|---|---|
| `static` | Plain HTML pages — fastest, no browser overhead |
| `playwright` | JS-rendered pages; uses stealth args and randomised UA |
| `scroll` | Infinite-scroll feeds; scrolls until height stops growing |
| `click_through` | List views where each item must be opened for full data |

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
POST /export/s3       upload CSV to S3
  body: { "bucket": "my-bucket", "key_prefix": "scraper-exports" }
  returns: { "bucket": "...", "key": "...", "url": "..." }
```

Set `S3_BUCKET` or provide a bucket in the request. Configure AWS credentials in the environment or use an IAM role. Downloads read 100 rows at a time. S3 uploads use an 8 MiB memory buffer and temporary disk space for larger files.

### Health

```
GET /health            API liveness, also available at /health outside the API prefix
GET /health/services   authenticated database, Redis, worker and Beat status
```

The dashboard checks services every 30 seconds. The database probe executes a query, the worker probe waits for a Celery ping, and the Beat probe checks the RedBeat lock (up to 30 seconds of lag). `inline` means the API runs scrapes itself. `unknown` means the service could not be checked.

## Tests

```bash
python -m unittest discover -s server/tests -v
pnpm run lint
pnpm run build
python server/e2e/dashboard.py
```

The browser test runs the production build on port 18645 using simulated API responses at desktop and phone widths. Install Chromium with `python -m playwright install chromium` or set `BROWSER_CHANNEL=chrome` to use an installed Chrome browser.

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
            └── is_duplicate()? --> verify Redis hits against current SQL rows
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

- **Four scrape modes** — static, Playwright, infinite-scroll, and click-through extraction
- **Anti-detection layer** — `--disable-blink-features=AutomationControlled`, rotating User-Agent pool, randomised jitter between page actions, randomised viewport per session
- **Data-quality gate** — results with no title and under 40 characters of content are rejected before dedup or storage; catches silent blocks, captcha redirects, and failed renders
- **Deduplication** — Redis remembers SHA-256 hashes for seven days. A matching current SQL row suppresses duplicate content at a new URL. Existing URLs refresh in place, including when content reverts.
- **Dynamic scheduling** — celery-redbeat stores schedules in Redis; add, enable, disable, or delete without restarting the Beat process (fully manageable via the `/schedules` UI)
- **Exports** — use `/exports` to download CSV, JSON or Markdown, or upload CSV to Amazon S3. All saved pages are included, regardless of search filters.
- **Retry logic** — Celery retries failed scrapes up to three times at 10-second intervals. Jobs stay active during retries. No usable pages yields `skipped`. Failed dispatch returns 503 and records a failed job.
- **JWT auth** — stateless token auth on all data and schedule endpoints
- **Rate limiting** — configurable delay before each fetch in the fetcher; slowapi on the API (10 req/min on `/scrape`, 30 req/min on `/data`)
- **Incremental scraping** — `last_seen_at` updated on re-visits; content updated in place, not duplicated
- **Docker Compose** — after configuring credentials, `docker compose up --build` starts all six services

## Deployment & Export Workflows (AWS)

Pre-made GitHub Actions workflows are included under `.github/workflows/` (manual dispatch by default so they do not fail before secrets are configured):

| Workflow | File | Purpose | Required Secrets |
|---|---|---|---|
| Deploy to EC2 | `.github/workflows/deploy-ec2.yml` | Pulls the chosen branch over SSH and runs `docker compose up -d --build --wait` on EC2 (with optional `deploy_frontend=false` when hosting the frontend on Vercel) | `EC2_HOST`, `EC2_SSH_KEY` (optional: `EC2_KNOWN_HOSTS`; vars: `EC2_USER`, `EC2_PORT`, `EC2_APP_DIR`) |
| Export to S3 Bucket | `.github/workflows/s3-export.yml` | Authenticates against `POST /api/token`, triggers `POST /api/export/s3`, and optionally verifies the uploaded object in S3 via AWS OIDC | `API_URL`, `AUTH_USERNAME`, `AUTH_PASSWORD` (optional vars: `S3_BUCKET`, `S3_KEY_PREFIX`, `AWS_REGION`; secret: `AWS_ROLE_TO_ASSUME`) |

Both workflows contain commented-out `push` / `schedule` triggers you can uncomment once repository secrets are set.

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `DATABASE_URL` | yes | PostgreSQL connection string |
| `REDIS_URL` | yes | Redis connection string |
| `SECRET_KEY` | yes | JWT signing secret |
| `AUTH_USERNAME` | yes | API login username |
| `AUTH_PASSWORD_HASH` | yes* | PBKDF2 password hash (`python -m api.auth`); `*` or set `AUTH_PASSWORD` |
| `FRONTEND_ORIGIN` | no | CORS allowed origin (default: http://localhost:3000) |
| `RATE_LIMIT_DELAY` | no | Seconds between requests (default: 1.5) |
| `AWS_ACCESS_KEY_ID` | S3 only | AWS credentials for S3 export |
| `AWS_SECRET_ACCESS_KEY` | S3 only | AWS credentials for S3 export |
| `AWS_REGION` | S3 only | AWS region (default: us-east-1) |
| `S3_BUCKET` | S3 only | Default bucket for `/export/s3` |

## License

This project is licensed under the [MIT License](LICENSE).
