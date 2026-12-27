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
            scraped_at=NOW, has_extracted_data=True, version_count=2, changed_at=NOW)


def check(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 880})
    page.set_default_timeout(12000)
    page.add_init_script("localStorage.setItem('scraper_token', 'test')")
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    jobs = []
    submitted = []
    schedules = []
    accounts = []
    admin = True
    expired_requests = []
    expired = False

    def respond(route):
        path = urlsplit(route.request.url).path.split("/api/")[-1]
        headers = {"access-control-allow-origin": "*", "access-control-allow-headers": "*",
                   "access-control-allow-methods": "GET, POST, PATCH, DELETE"}
        if route.request.method == "OPTIONS":
            return route.fulfill(status=204, headers=headers)
        if expired and path == "jobs":
            expired_requests.append(path)
            return route.fulfill(status=401, json={"detail": "Unauthorized"}, headers=headers)
        if path == "health":
            data = {"status": "ok"}
        elif path == "me":
            data = {"username": "operator" if admin else "member", "admin": admin}
        elif path == "health/workers":
            data = dict(status="online", limits=dict(soft_seconds=300, hard_seconds=330, memory_kib=524288,
                        tasks_per_child=100), workers=[dict(name="worker-01", active=1, capacity=2, uptime=1200, received=34)])
        elif path == "accounts":
            if route.request.method == "POST":
                data = dict(id="abc", username=route.request.post_data_json["username"], enabled=True, created_at=NOW)
                accounts.append(data)
            else:
                data = accounts
        elif path == "accounts/abc":
            accounts[0]["enabled"] = route.request.post_data_json["enabled"]
            data = accounts[0]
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
            data = dict(**PAGE, content="Detailed result text", content_hash="after", extracted_data={"fields": {"Price": "42"}})
        elif path == "data/1/versions/1":
            data = dict(number=1, title=PAGE["title"], created_at=NOW, content="Original result text", content_hash="before",
                        content_truncated=True,
                        extracted_data={"fields": {"Price": "31"}})
        elif path == "selectors/preview":
            data = dict(url=URL, truncated=False, elements=[
                dict(tag="h1", selector="#guide", text="Product guide", group_selector="h1", group_count=1),
                dict(tag="span", selector="span:nth-of-type(1)", text="$42", group_selector="span.price", group_count=2),
                dict(tag="span", selector="span:nth-of-type(2)", text="$31", group_selector="span.price", group_count=2),
            ])
        elif path in ("scrape", "jobs/1/retry"):
            if path == "scrape":
                submitted.append(route.request.post_data_json)
            job_id = len(jobs) + 1
            data = dict(job_id=job_id, url=URL, mode=submitted[-1]["mode"], progress=15,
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
            if route.request.method == "POST":
                schedules.append(dict(**route.request.post_data_json, id=1, cron="*/15 * * * *", enabled=True))
                data = {"id": 1, "status": "scheduled"}
            else:
                data = schedules
        elif path == "export/ticket":
            assert route.request.post_data_json["format"] == "json"
            data = {"ticket": "test-ticket"}
        elif path == "export/download":
            assert route.request.method == "POST" and route.request.post_data == "ticket=test-ticket"
            headers["content-disposition"] = "attachment; filename=pages.json"
            data = [PAGE]
        elif path == "export/s3":
            options = route.request.post_data_json
            if not options.get("bucket"):
                return route.fulfill(status=400, json={"detail": "No S3 bucket configured"}, headers=headers)
            data = dict(bucket=options["bucket"], key=options["key_prefix"] + "/pages.csv")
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
    page.get_by_role("radio", name="Crawl").check()
    page.get_by_label("Max pages").fill("7")
    page.get_by_label("Max depth").fill("2")
    page.get_by_role("button", name="Pick visually").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="$42").click()
    dialog.get_by_label("All 2 matches").check()
    dialog.get_by_label("Field name").fill("Price")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="Add field").click()
    page.get_by_role("button", name="Start scrape").click()
    page.get_by_text("Fixture log entry").first.wait_for()
    assert submitted[0]["mode"] == "crawl" and submitted[0]["max_pages"] == 7
    assert submitted[0]["max_depth"] == 2 and submitted[0]["selectors"] == {"Price": "span.price"}
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Cancel job").click()
    page.get_by_role("button", name="Retry job").click()
    page.wait_for_function("document.body.innerText.includes('#2')")
    jobs[0].update(status="done", progress=100, finished_at=NOW, can_retry=True, webhook_status="pending")
    page.get_by_text("Sending webhook…").wait_for()
    jobs[0].update(webhook_status="delivered")
    page.get_by_text("Webhook delivered.").wait_for()
    page.get_by_text("Product guide", exact=True).first.click()
    page.get_by_text("Detailed result text").wait_for()
    page.get_by_role("button", name="Version history").click()
    page.get_by_text("Original", exact=True).wait_for()
    assert "truncated" in page.locator(".history-body").inner_text()
    assert not page.get_by_text("The current content matches this earlier version.").count()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    for name in ("jobs", "pages", "schedules", "exports", "auth", "dashboard"):
        page.goto(BASE + "/" + name, wait_until="networkidle")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        if name == "pages":
            with page.expect_request(lambda r: "/data?" in r.url and "changed=true" in r.url):
                page.get_by_label("Changed pages only").check()
        if name == "schedules":
            page.get_by_label("Target URL").fill(URL)
            page.get_by_label("Scrape mode").select_option("pagination")
            page.get_by_label("Next page selector").fill("a.more")
            page.get_by_label("Webhook notifications").select_option("changes")
            page.get_by_role("button", name="Create schedule").click()
            page.get_by_text(URL, exact=True).wait_for()
            assert schedules[0]["next_selector"] == "a.more" and schedules[0]["notify_on"] == "changes"
        if name == "exports":
            assert "1 saved page," in page.get_by_text("regardless of search filters").inner_text()
            page.get_by_role("radio", name="JSON").check()
            with page.expect_download() as dl:
                page.get_by_role("button", name="Download JSON").click()
            assert "Product guide" in dl.value.path().read_text()
            upload = page.get_by_role("button", name="Upload CSV to S3")
            upload.click()
            page.get_by_text("No S3 bucket configured").wait_for()
            page.get_by_label("Bucket").fill("test-bucket")
            page.get_by_label("Key prefix").fill("guides")
            upload.click()
            page.get_by_text("Uploaded to s3://test-bucket/guides/pages.csv").wait_for()
            assert not page.get_by_text("No S3 bucket configured").count()
    page.goto(BASE + "/admin")
    page.get_by_text("worker-01", exact=True).wait_for()
    page.get_by_label("Username").fill("member")
    page.get_by_label("Password", exact=True).fill("example-password")
    page.get_by_role("button", name="Create account").click()
    page.get_by_role("button", name="Disable").click()
    page.get_by_role("button", name="Enable").wait_for()
    assert not accounts[0]["enabled"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    admin = False
    page.goto(BASE + "/admin")
    page.get_by_text("Administrator access required.").wait_for()
    assert not page.get_by_text("worker-01").count()
    page.goto(BASE + "/exports", wait_until="networkidle")
    assert not page.get_by_label("Bucket").count()
    expired = True
    page.clock.install()
    page.goto(BASE + "/jobs")
    notice = page.get_by_role("main").get_by_role("alert")
    notice.wait_for()
    assert notice.get_by_role("button", name="Try again").count() == 0
    page.clock.fast_forward(6000)
    notice.get_by_role("link", name="Sign in again").click()
    page.get_by_label("Username").wait_for()
    assert expired_requests == ["jobs"], "Polling continued after session expiry"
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
