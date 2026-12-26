"""Run after pnpm build. No external requests or user credentials needed."""
import os
import subprocess
import time
from urllib.request import urlopen
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:18645"
NOW = "2026-07-01T10:15:00"
URL = "https://example.org/guide"
PAGE = dict(id=1, title="Product guide", url=URL, content_preview="An example paragraph.",
            scraped_at=NOW, has_extracted_data=True)


def check(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 880})
    page.set_default_timeout(12000)
    page.add_init_script("localStorage.setItem('scraper_token', 'test')")
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    jobs = []

    def respond(route):
        path = urlsplit(route.request.url).path.split("/api/")[-1]
        headers = {"access-control-allow-origin": "*", "access-control-allow-headers": "*",
                   "access-control-allow-methods": "GET, POST, PATCH, DELETE"}
        if route.request.method == "OPTIONS":
            return route.fulfill(status=204, headers=headers)
        if path == "health":
            data = {"status": "ok"}
        elif path == "health/services":
            data = dict(database="online", redis="online", worker="online", beat="online")
        elif path == "stats":
            data = dict(total_pages=1, total_jobs=len(jobs), total_schedules=0, active_schedules=0,
                        jobs_by_status=dict(running=0, queued=0, retrying=0, done=0, failed=0,
                                            skipped=0, cancelled=0))
        elif path in ("jobs", "data"):
            items = jobs if path == "jobs" else [PAGE]
            data = dict(items=items, total=len(items), limit=20, skip=0)
        elif path == "data/1":
            data = dict(**PAGE, content="Detailed result text", extracted_data={"fields": {"Price": "42"}})
        elif path in ("scrape", "jobs/1/retry"):
            job_id = len(jobs) + 1
            data = dict(job_id=job_id, url=URL, mode="static", progress=15,
                        created_at=NOW, status="running", error=None, finished_at=None, can_retry=False)
            jobs.insert(0, data)
        elif path == "jobs/1/cancel":
            data = jobs[0]
            data.update(status="cancelled", finished_at=NOW, can_retry=True)
        elif path.startswith("status/"):
            job = next(j for j in jobs if j["job_id"] == int(path.split("/")[1]))
            data = dict(**job, events=[dict(status=job["status"], progress=job["progress"],
                                            message="Fixture log entry", created_at=NOW)],
                        results=[PAGE] if job["status"] == "done" else [])
        elif path == "schedules":
            data = []
        elif path == "export":
            data = [PAGE]
        else:
            return route.fulfill(status=404, headers=headers)
        return route.fulfill(json=data, headers=headers)

    page.route("**/api/**", respond)
    page.goto(BASE + "/dashboard")
    page.get_by_text("Product guide", exact=True).first.wait_for()
    if width < 700:
        page.get_by_role("button", name="Open navigation").click()
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Open navigation").click()
    page.get_by_role("navigation").get_by_text("New scrape", exact=True).click()
    page.get_by_label("Target URL").fill(URL)
    page.get_by_role("button", name="Start scrape").click()
    page.get_by_text("Fixture log entry").first.wait_for()
    page.get_by_role("button", name="Cancel job").click()
    page.get_by_role("button", name="Retry job").click()
    page.wait_for_function("document.body.innerText.includes('#2')")
    jobs[0].update(status="done", progress=100, finished_at=NOW, can_retry=True)
    page.get_by_text("Product guide", exact=True).first.click()
    page.get_by_text("Detailed result text").wait_for()
    for name in ("jobs", "pages", "schedules", "exports", "auth", "dashboard"):
        page.goto(BASE + "/" + name, wait_until="networkidle")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if name == "exports":
            page.get_by_role("radio", name="JSON").check()
            with page.expect_download() as dl:
                page.get_by_role("button", name="Download JSON").click()
            assert "Product guide" in dl.value.path().read_text()
    assert not errors, errors
    print(f"Passed at {width}px")
    page.close()


if __name__ == "__main__":
    proc = subprocess.Popen(["node", "node_modules/next/dist/bin/next", "start",
                             "-H", "127.0.0.1", "-p", "18645"])
    try:
        for _ in range(60):
            if proc.poll() is not None:
                raise RuntimeError("Next.js did not start")
            try:
                with urlopen(BASE + "/auth", timeout=2):
                    break
            except OSError:
                time.sleep(0.25)
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"), headless=True)
            for size in (1366, 375):
                check(browser, size)
            browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
