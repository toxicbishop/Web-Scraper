"""HTTP requests over pools bound to verified public IP addresses."""
from urllib.parse import urlsplit

import requests
import urllib3

from scraper.security import public_addresses, validate_public_http_url


def public_request(method, url, *, headers=None, data=None, timeout=15, stream=True):
    validate_public_http_url(url, resolve_dns=False)
    prepared = requests.Request(method, url, headers=headers, data=data).prepare()
    parts = urlsplit(prepared.url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    ip = public_addresses(parts.hostname, port)[0][4][0]
    target = prepared.path_url
    if not target.startswith("/") or target.startswith("//"):
        raise ValueError("Invalid request path")
    prepared.headers["Host"] = parts.netloc
    if parts.scheme == "https":
        pool = urllib3.HTTPSConnectionPool(ip, port, server_hostname=parts.hostname,
            assert_hostname=parts.hostname, cert_reqs="CERT_REQUIRED", ca_certs=requests.certs.where())
    else:
        pool = urllib3.HTTPConnectionPool(ip, port)
    limits = urllib3.Timeout(connect=timeout[0], read=timeout[1]) if isinstance(timeout, tuple) else urllib3.Timeout.from_float(timeout)
    try:
        raw = pool.urlopen(method, target, body=prepared.body, headers=prepared.headers,
                           redirect=False, retries=False, preload_content=False, timeout=limits)
    except urllib3.exceptions.NewConnectionError as exc:
        pool.close()
        raise requests.exceptions.ConnectionError(str(exc)) from exc
    except urllib3.exceptions.TimeoutError as exc:
        pool.close()
        raise requests.exceptions.Timeout(str(exc)) from exc
    except urllib3.exceptions.HTTPError as exc:
        pool.close()
        raise requests.exceptions.ConnectionError(str(exc)) from exc
    response = requests.adapters.HTTPAdapter().build_response(prepared, raw)
    close = response.close

    def close_response():
        try:
            close()
        finally:
            pool.close()

    response.close = close_response
    if not stream:
        try:
            response.content
        finally:
            response.close()
    return response


def public_get(url, **kwargs):
    return public_request("GET", url, **kwargs)


def public_post(url, **kwargs):
    return public_request("POST", url, **kwargs)
