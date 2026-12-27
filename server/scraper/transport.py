"""HTTP transport that connects only to the IP addresses it has verified."""
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from scraper.security import public_addresses, validate_public_http_url


class PublicAdapter(HTTPAdapter):
    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        url = validate_public_http_url(request.url, resolve_dns=False)
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = public_addresses(parts.hostname, port)
        ip = addresses[0][4][0]
        options = {"assert_hostname": parts.hostname, "server_hostname": parts.hostname} if parts.scheme == "https" else {}
        return self.poolmanager.connection_from_host(ip, port, parts.scheme, pool_kwargs=options)

    def send(self, request, **kwargs):
        parts = urlsplit(request.url)
        request.headers["Host"] = parts.netloc
        return super().send(request, **kwargs)


def public_request(method, url, **kwargs):
    """Keep the session alive until the streaming response is closed."""
    session = requests.Session()
    session.trust_env = False
    session.mount("http://", PublicAdapter())
    session.mount("https://", PublicAdapter())
    try:
        response = session.request(method, url, allow_redirects=False, **kwargs)
    except BaseException:
        session.close()
        raise
    close = response.close

    def close_response():
        try:
            close()
        finally:
            session.close()

    response.close = close_response
    return response


def public_get(url, **kwargs):
    return public_request("GET", url, **kwargs)


def public_post(url, **kwargs):
    return public_request("POST", url, **kwargs)
