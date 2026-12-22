import ipaddress
import socket
from urllib.parse import urlparse

_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")


def _is_public_ip(ip_str: str) -> bool:
    """Return True only if ip_str is a globally routable IP address."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return addr.is_global and not addr.is_multicast


def validate_public_http_url(raw_url: str, *, resolve_dns: bool = True) -> str:
    """
    Validate that raw_url is an http(s) URL targeting a public host.
    Raises ValueError for invalid schemes, credentials, or private/loopback/link-local targets.
    """
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("URL is required")

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("Only http and https URLs are allowed")

    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("URL must include a valid hostname")

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
        raise ValueError("Target host is not allowed")

    # Check IP literals directly (handles decimal/hex/IPv6 normalized by ipaddress when bracketed).
    try:
        addr = ipaddress.ip_address(hostname)
    except ValueError:
        addr = None

    if addr is not None:
        if not _is_public_ip(str(addr)):
            raise ValueError("Target IP address is not publicly routable")
        return url

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        try:
            infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"Could not resolve target host: {hostname}") from exc

        if not infos:
            raise ValueError(f"Could not resolve target host: {hostname}")

        for info in infos:
            resolved_ip = info[4][0]
            # Strip IPv6 scope ID if present (e.g. fe80::1%eth0)
            resolved_ip = resolved_ip.split("%", 1)[0]
            if not _is_public_ip(resolved_ip):
                raise ValueError("Target resolves to a non-public IP address")

    return url
