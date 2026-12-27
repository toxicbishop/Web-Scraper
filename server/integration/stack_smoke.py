"""Check a deployed stack. Credentials are read from environment variables."""
import argparse
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = build_opener(NoRedirect())


def request(base, path, *, token=None, method="GET", body=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(base.rstrip("/") + path, method=method, headers=headers,
                  data=json.dumps(body).encode() if body is not None else None)
    with opener.open(req, timeout=10) as response:
        content = response.read()
        return json.loads(content) if content else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", required=True, help="API origin, without /api")
    parser.add_argument("--frontend", help="Frontend origin to check its API proxy")
    parser.add_argument("--exercise-schedule", action="store_true", help="Create, toggle and delete a test schedule")
    parser.add_argument("--target", help="Submit a real scrape to this public URL and wait for completion")
    args = parser.parse_args()
    username, password = os.getenv("SMOKE_USERNAME"), os.getenv("SMOKE_PASSWORD")
    if not username or not password:
        parser.error("SMOKE_USERNAME and SMOKE_PASSWORD are required")
    deadline = time.monotonic() + 90
    while True:
        try:
            assert request(args.api, "/api/health")["status"] == "ok"
            token = request(args.api, "/api/token", method="POST",
                            body={"username": username, "password": password})["access_token"]
            services = request(args.api, "/api/health/services", token=token)
            if any(services.get(name) != "online" for name in ("database", "redis", "worker", "beat")):
                raise RuntimeError("Services are not ready")
            if args.frontend:
                assert request(args.frontend, "/api/health")["status"] == "ok"
                assert request(args.frontend, "/api/me", token=token)["username"] == username
            break
        except (HTTPError, URLError, TimeoutError, RuntimeError, AssertionError, KeyError):
            if time.monotonic() >= deadline:
                raise SystemExit("Stack did not become ready") from None
            time.sleep(3)
    print("API, authentication, database, Redis, worker and Beat are ready.")
    if args.frontend:
        print("Frontend API proxy is ready.")
    if args.exercise_schedule:
        schedule = request(args.api, "/api/schedules", token=token, method="POST",
                           body={"url": "https://93.184.216.34/", "minute": "0", "hour": "0",
                                 "day_of_month": "1", "month_of_year": "1"})
        path = f"/api/schedules/{schedule['id']}"
        try:
            for enabled in ("false", "true"):
                request(args.api, path + "?enabled=" + enabled, token=token, method="PATCH")
        finally:
            request(args.api, path, token=token, method="DELETE")
        print("Schedule lifecycle passed.")
    if args.target:
        job = request(args.api, "/api/scrape", token=token, method="POST", body={"url": args.target})
        deadline = time.monotonic() + 360
        while time.monotonic() < deadline:
            status = request(args.api, f"/api/status/{job['job_id']}", token=token)["status"]
            if status == "done":
                print("Scrape completed.")
                return
            if status not in ("queued", "running", "retrying"):
                raise SystemExit(f"Scrape ended with status {status}")
            time.sleep(2)
        raise SystemExit("Scrape did not finish before the timeout")


if __name__ == "__main__":
    main()
